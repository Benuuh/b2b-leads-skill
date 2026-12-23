---
name: b2b-leads
metadata:
  version: "2.12.1"
description: "Skill 2.12.1 · Enrich a fixed roster with evidenced public business phone numbers, emails and addresses, or research B2B companies from multiple public discovery sources and continue acquisition batches. Use for 已有企业名单补电话、邮箱、地址 or finding and qualifying prospective business customers. Internal candidate."
---

# B2B customer research

## 先区分任务

已有选定企业名单、要求补全电话、邮箱或地址时，先查 `capabilities`，按 [联系方式补全合同](references/contact-enrich.md) 使用 `mode: contact_enrich`。按输入全量交付，不重评企业。原研究的候选数量、官网长度门槛、资格筛选、渠道达标和去重交付只适用于发现新企业。未指定 mode 的旧批次保持原流程。两种模式都遵守访问、排除和授权边界。

> Skill 2.12.1 · 核心 2.12.1 · 研究规则 b2b-policy-3-cn1 · 补全规则 contact-1。候选版，尚未完成生产验收。先核对 capabilities 和发布清单。

## 边界（每次启动先读）

Skill 只能引用已注册的 Tool；不得扩大数据范围、降低证据要求、绕过确认策略。每次启动先跑 `capabilities` 确认 tool 列表与密钥状态（`secrets` 字段），再执行任何动作。

| 不许做 | 具体表现 | 违反时 |
| --- | --- | --- |
| 扩大数据范围 | 读不属于当前 run 的公司、别的 workspace 的名单 | 拒绝并报告 |
| 降低证据要求 | 没证据就 `advance`；拿搜索摘要当事实 | 拒绝，要求补证据 |
| 绕过确认 | 未经确认就 `export` / `suppressions` / `delete-company` | 拒绝，先请求用户确认 |
| 自行扩表 | 往 spec 塞未注册字段或运算符 | core 报错；不得改 core 绕过 |
| 隐式重试 | 网络失败后换参数重试，同一条算两次 | 相同 chunk 重放；超出记 `unknown_outcome` |

被拒之后 run 怎么走：单次被拒 → 动作不执行、状态不变、继续；连续 3 次被拒 → 自动 `pause`，reason=`repeated_denied`。

并发与页数不算扩大数据范围：同一 run 内多开连接、多抓页面是"同一范围内的效率"；跨 run、跨 workspace 才算扩大。

## 多渠道结构化发现（multisource-1，可选）

`discover` 把公开数据源返回的记录按 `record_kind` 分流：`entity` 只进**未核实候选池**；`market_stat` 是独立的市场统计，只用于选地区/品类，**永不进企业候选池或 discovered/qualified**；`event` 单独保存公告或交易及各方角色。未核实候选不是候选公司，不进合格计数、不进去重池；只有带官网证据 `advance` 之后才算。`discover --list` 的数字永远不能加进 discovered/qualified。

先看 `brief` 的 `discovery_plan`（已创建 run 用 `discover --run RUN --plan`）：适用来源、目标角色、国家、检索词及当地语言别名、HS 提示、数据年份、页数预算和费用。`frozen` 是创建时冻结的计划，`live` 是当前注册表和凭据状态。`ready` 只表示可用，不等于本次成功返回；用 `sources --run RUN` 看 supported / configured / returned 三项。

```bash
control.py discover --run RUN --plan
control.py sources --run RUN
control.py discover --run RUN --source outdoor_retailer_buyers --category "CAMP & HIKE"
control.py discover --run RUN --source canada_importers --hs 940179 --partner CN --year 2024
control.py discover --run RUN --source cantonfair365_suppliers --limit 20
control.py discover --run RUN --source cantonfair365_products --limit 20
control.py discover --run RUN --source eu_ted --limit 200
control.py discover --run RUN --list --kind entity|market_stat|event [--source X] [--cursor N]
control.py discover --run RUN --reject <id> --reason "..."   # reason 必填，空串报错
control.py discover --run RUN --explain <id> --yes           # 解密原始记录信封，需人确认
control.py import-table --run RUN --file table.csv --source outdoor_retailer_buyers \
  --source-url URL --collected-at 2026-12-23T13:18:54Z \
  --filter "COUNTRY=USA;CORE CATEORY=CAMP & HIKE"
```

- 新来源：`outdoor_retailer_buyers` 美国 Outdoor Retailer 买家表（entity，角色 retailer，类别是展会分类）；`canada_importers` 加拿大政府 CID（需要 `--hs` 与 `--partner`；整组统计走 market_stat，单家金额留空，不推断具体 SKU 或当前意向）；`eu_ted` 分 buyer / supplier 并另存 event；`eurostat_comext` 只产 market_stat；`google_places` 优先稳定 place id。
- 中国大陆：`cantonfair365_suppliers` 查广交会365 参展商（中文关键词覆盖更好），`cantonfair365_products` 查展品后按店铺聚合成展商（英文“camping chair”覆盖更好）；两者都需要行业或关键词，返回 entity / 角色 supplier。展区、展位、标签只是当届平台展示线索，不代表资质或主营，仍需官网核实。`google_places` 仍要有 `PROVIDER_CREDENTIAL_KEY` 才能用；它经系统/环境代理访问固定端点，`sources` 显示 configured=false 时 `discover all` 会跳过。
- 未指定 HS 时**跳过**统计源，不再默认 HS 84；`discover all` 跳过不适用、缺参数或缺凭据的来源并在结果 `skipped` 说明。单源失败不阻塞其他源（`source_error`/`source_empty`/`source_limit`/`source_parse_error`/`source_rate_limited`/`source_access_denied`）；本轮可用来源全部失败才置 `partial_no_source`，保留已有候选。仍有用 `--legacy-search` 回人工流程。
- `import-table` 只收 `.csv` / `.xlsx`，拒绝宏、公式和外部链接。必须给来源网址、带时区的采集时间、筛选条件；文件哈希、工作表、行定位、原表头和原行自动保存。筛选写成 `COLUMN=v1|v2;COLUMN2=v` 时同时做精确行筛选；不写 `=` 只记录筛选说明。网页表头变了报 `source_parse_error`，不静默跳过。
- **来源记录只是待核线索，官网逐字段取证和 advance 仍然必须**。`advance` 候选里用 `discovery_links: ["psc_..."]`（最多 20 个，来自 `--list` 的 id）保留出处；核心在企业入池同事务写关联。导出自动追加「采购证据」「渠道贡献」（有统计时加「市场统计」），主表与原有四表不变。
- 先看 `capabilities` 的 `secrets`：信封密钥生产缺失会**拒绝启动**，开发降级明文并打 `dev-insecure`；游标密钥配了就必须 ≥32 字节。结构化源已含中国大陆（广交会365）但未覆盖东南亚；不自动 JS 渲染。

## 名单之后：开发信（下游 skill）

本 Skill 只产出名单与证据，不发信。需要写信时交给独立的 `outreach-letter` skill：输入 `company_id` + 证据 + 联系人角色 + 阶段，输出 `letters/<company_id>.md` 交人工发送。证据为空不生成信；每封信必须能指回一条证据。

Turn the user's customer requirements into a sourced company list. Reuse this project's durable Python core for qualification, channel checks, deduplication, suppression, scoring, progress and export. The Skill is the only entrypoint; commands call the core directly without an HTTP API or login. Do not automatically send outreach, write CRM records, buy sources or ask for a new API key.

## Start or continue

Read [the controller reference](references/controller.md) for commands. Read [the segment configuration](references/segment-spec.md) before writing a new customer spec, [the confirmation flow](references/segment-brief.md) before `brief` or `create`, and [the evidence contract](references/evidence-contract.md) before importing candidates. Use the checkout's `.venv/Scripts/python.exe` to execute this Skill's `scripts/control.py`. An installed `project.json` selects a verified, frozen Skill/core release while keeping database configuration and business artifacts in the original project. If release verification fails, reinstall or select a verified previous release; do not bypass the failure by calling development code. The controller prepares only PostgreSQL and the isolated Skill schema. Never expose database credentials.

- Extract the customer definition: industry, countries, product/service, customer type, exclusions, quantity and any channel requirement. Ask one grouped clarification only when the target country or the customer definition is missing.
- New research freezes as `spec_version: 2` even when the field is omitted. `capabilities.default_spec_version` is 2. Explicit `spec_version: 1` keeps v1 semantics and the historical stored shape. Saved runs keep the version already frozen on them; do not re-decide a v1 run with v2 conditions. For speed-first v2 tasks, explicitly set `execution_policy.company_workers: 4`, `snapshot_every_new_qualified: 5`, and `snapshot_interval_seconds: 300`. Keep the ordinary zero-paid-source defaults: quantity 200, candidate budget 600, cumulative nonpaused run time 8 hours (a v2 spec may set `time_limit_hours` 1–72 to freeze another limit), Chinese Excel delivery. Those are budget caps, not a promise that the run will finish that quantity or that clock time. Read the saved run's limits instead of restating another denominator.
- Run `capabilities` before inventing conditions. Only registered fields and operators are accepted; unsupported conditions fail with a path instead of being silently dropped. Do not hardcode one country's headquarters, phone format or business model for another task. Read `discovery_limitations` and repeat them in the confirmation: new v2 runs freeze `shared-page-budget-1` for shared-directory page accounting, but that budget does not enable automatic directory collection or automatic JS rendering. Runs without the frozen contract refuse automatic shared collection. Country evidence is still legacy literal matching, and structured discovery sources do not cover Southeast Asia.
- Before every new `create`, including when the requirements already look complete, run offline `brief --spec-json` (default `--method per_company`; use `--method directory_batch` only when the user explicitly wants a directory batch) and show `confirmation_summary.headline` in full Chinese, one line per field: `目标`、`硬条件`（each `must_have` verbatim, one condition per line）、`unknown` 与 `exclusions`、`数量`、`预算`、`预计`（`estimate`，粗估耗时与 token，行首标注方法）、`限制`、`confirm_prompt`. Do not add, drop, or reverse a condition, and do not turn a suggestion into a hard requirement. Say once that the estimate is an uncalibrated planning range, not a measured cost or a promise. Then save the full `confirmation_summary` (`fields` and `sections` included) to an ignored local file such as `.runtime/b2b-leads/brief-<spec_hash[:8]>.json`, give its path as 「完整口径与哈希」, add one line for inferred source labels, and wait. Paste `sections` verbatim when the user asks for the complete version. Only 「确认」, 「就按这份建议执行」, or 「直接跑」 **after that summary was shown** confirms that version. Silence, a vague reply, a question, or 「直接跑」 said before the summary do not confirm it and must not create a run. If the same reply also changes any confirmed value, treat it as a revision: run `brief` again, show the new headline, and wait. Each confirmation applies only to that summary's `confirm_hash`.
- Pass that `confirm_hash` to `create --confirm-hash`. A missing or different hash returns `SEGMENT_NOT_CONFIRMED` and does not create a run. The hash only checks that the submitted config matches the summary. It is not an identity audit and does not prove who confirmed, what they wrote, or when. A direct core call can compute the hash; do not tell the user they confirmed unless you showed the summary and received an explicit reply afterward.
- If the user requests exclusion of existing customers, locate the supplied file or ask for its location together with any other missing requirements. Put observed company/domain/email/phone identifiers into the spec's `exclusions` and record the file hash and count in the checkpoint without echoing customer details. A customer file is not an independent exclusion mechanism: identifiers that were not written into `exclusions` are not excluded, and the summary shows only the count and list hash. The backend also applies its current global suppression list, which can change during the run and is not frozen by the confirmation hash.
- Create a new descriptive `--run` once per intentional new request and record it. Continue an existing request with exactly the same run; after an interrupted `create`, retry its original spec, run, and confirm hash. Do not infer continuation from two similar goals. Resume, supplement, reassess, append, advance, finish, export, live, and extend-research of an existing run do not need another confirmation. `extend-research` does not rewrite the original confirmation record. A run whose plan has no `segment_brief` is reported as 「历史批次，无确认记录」.
- `create` freezes the normalized configuration, configuration hash, confirmation record, rule version and release, and starts the research clock. Inspect `status` before resuming saved work. New v2 runs freeze `shared-page-budget-1`. Automatic collection of restricted directories and JS rendering remain unavailable.

## Research, precheck and admit

Use the current Agent's available native internet search and page-open tools. Start with information-rich directories and association member pages that can support multiple companies. Batch independent queries and page opens up to the available tool limits; use a tool's multi-query/multi-URL input when supported. Do not research one company from start to finish before discovering the next. Search snippets are discovery hints, not factual evidence. If tools are unavailable, save a checkpoint and pause; explain the missing capability without inventing results or falling back to a paid provider.

After the target is confirmed, look for relevant national and local (state, provincial, city or port) associations as well as other public directories and registries. When an accessible local directory exists, attempt at least one relevant to the target region; otherwise record why it was not found or could not be accessed. Keep a source ledger in the checkpoint or a referenced run artifact: name, URL, evidence of directory identity and relevance, check time, access/public status, expected fields, pages viewed, discovered entries and reason for unavailability. Distinguish untried, inaccessible and viewed with no relevant entries. Never treat membership or category alone as proof of qualification; bind each observed field to its own entry and retain its original excerpt. Confirm website ownership independently.

New v2 runs freeze `shared-page-budget-1`: an explicit shared-directory reservation charges one list page once, and a detail page also counts against that company's page cap. Pages the Agent opens with its own tools are not charged unless they go through that reservation. Tool counters are not a substitute. Do not start automatic shared-directory collection; runs without the frozen contract refuse it. Automatic JS rendering is unavailable; do not bypass access controls, robots, CAPTCHA or rate limits. When a source or search is unavailable, record the exact tool/path and reason, try an allowed alternative, and pause with a checkpoint if no usable source remains. A failure on one network path does not prove universal inaccessibility.

For each candidate establish identity and the requested qualification facts: headquarters or operating country, business model, own products/services, customer industries. Once necessary facts and a confirmed official website are ready, hand the candidate to `advance` even if its channel is missing: the core can fetch the missing channels concurrently while the Agent discovers more companies. Do not manually open Contact/Team pages first when the core can do that bounded work. Include channels already observed on the company's own page; under the default per-company protocol a directory row alone does not supply a channel. Use native research for channels still missing after processing or when no usable official site exists. Facts must be bound to the candidate itself: an excerpt must name the company as its subject. Customer stories, partner capabilities, group pages, search summaries, assertions and confidence scores never prove the candidate's own offering. Confirm an official website belongs to this company before attaching it; a matching name alone is insufficient. A shared domain may hold distinct legal entities: keep entity evidence and do not merge on domain alone.

Record every fact and channel as its own observation with source URL, collection time, method and a short excerpt containing the actual value. Never infer an email. A contact form counts only after observing email/message inputs; a Contact link is not a form. Prefer official public business channels and keep directory origin visible.

Submit the first 5 evidence-ready companies with `advance --run ... --chunk ... --input-json ...`; then use chunks of 10–20. `advance` prechecks the complete chunk, appends atomically, and processes bounded work in one controller startup. While that bounded command is running, continue independent discovery when the environment permits. Use the returned progress instead of an extra unchanged `status` or `export` each round. A rejected draft never partially commits: use offline `validate-input` to isolate the admissible subset and resubmit it under a new chunk. When using separate `append`, run `validate-input` first. Never strip an unsupported condition to make it pass; replay the original input and chunk after an interruption.

## Per-company evidence (default)

The next batch defaults to `per_company`: directories and search results only discover companies. Qualification (operating/headquarters country, own products and services) and every contact channel must come from the company's own About, Contact or product page. A directory row may still carry the company name and the discovery URL; it must not patch qualification, email or phone.

Record each company with: the official website URL, the page URL where each fact was observed, the literal excerpt, the collection time and the method. The excerpt must start with the company name. Nothing is inferred: no guessed mailbox, no phone assembled from fragments, no country taken from a "Hotfrog United States" label.

A company without a usable official website degrades to `needs_review` or is dropped. Do not use its directory row to complete qualification or channels, and do not submit a company whose chain is only directory evidence under this protocol.

Directory discovery stays native, page by page: open each list/detail page with the Agent's own tools. Never run a local script or loop that batch-crawls a directory. For every page write one `source_ledger` entry to the checkpoint or the referenced run artifact:

```json
{"url":"https://directory.example/list/outdoor?page=3","page":3,"entries":25,"relevant":11,"selected":8,
 "collected_at":"2026-11-15T03:20:00+00:00","failure":null}
```

`entries` counts rows on the page, `relevant` those matching the target, `selected` those taken forward. A failed page records the exact reason in `failure` and invents no counts. The ledger describes discovery; it is not the shared page budget and does not charge pages.

## Search and fetch rules

Build discovery queries from category, country and channel words; a brand name alone is not a query. Run 3–5 variants per round, for example `outdoor furniture dealers United States contact email`, `party rental companies USA phone`, `永康 保温杯 厂家 外贸 联系方式`. Snippets stay discovery hints, never evidence.

Classify every page before using it as evidence:

- `readable` only when the status is 2xx, the visible text (scripts, styles, noscript and SVG removed) is at least 600 characters, and the page is not a challenge page. Recognize a challenge by its title or a short body: `Just a moment`, `Attention Required`, `Access Denied`, `Too Many Requests`, `Enable JavaScript and cookies`, `Checking your browser`, `Verify you are human`. A bare `captcha` or `cloudflare` mention is script noise (reCAPTCHA footers, email obfuscation) and is not a challenge by itself.
- On an unreadable page, retry once with the company's Contact or About page. If it stays unreadable, mark the company `needs_review` with reason `page_unreadable`, do not count it, and record no fact or channel from that page.
- A non-2xx fetch is a result, not an error: it proves nothing about whether the company has a channel.
- A cross-origin redirect is refused by the fetch tool; retry the target URL it names instead of treating the redirect as a failure.

Record `{url, status, chars, readable}` per page in the checkpoint, and report page, readable and empty counts at delivery.

## Evidence first, minimal sufficiency

The core reuses saved evidence before any request. A company whose necessary conditions and channel policy already have valid, sourced evidence finishes with zero network requests. Fetch only the missing items; do not re-crawl an official site when nothing is missing.

Stop at the delivery policy: with `mode: any` one qualifying observed channel (email, phone or form) is enough; `mode: all` and named-person policies require every listed item. Extract all needed observations from an opened page in one pass. Once evidence is sufficient, advance that company immediately; keep uncertain companies in a separate missing-evidence queue. Do not collect social profiles, employee counts or extra contacts that the task did not request. When a fact stays unknown, report it as unknown with its field name instead of downgrading the rule.

Use `supplement --company-id ... --operation-key ...` to add incremental evidence for a retained company. It preserves old evidence and times, recomputes only affected decisions, creates no new candidate and performs no HTTP/DNS. Never rename a company to force a new candidate.

## Pause, concurrency, finish and deliver

`status --action pause` preserves a run across breaks and stops the cumulative clock; resume only this requested run with `process --resume`. Save the checkpoint before pausing when possible. Committed operations record their input hashes; retry the original input, run and chunk/operation key after an interruption rather than creating a new batch.

`process` runs a bounded number of jobs; a v2 run uses its frozen `execution_policy.company_workers` (default 2) and `--workers` may narrow it. Page, target and time budgets are reserved before dispatch, so parallel workers cannot overspend. A command deadline bounds new claims and physical request timeouts; in-flight requests finish under their own bound. If consecutive tool/network failures trip the circuit breaker, stop dispatching, keep the checkpoint and deliver what exists with the blocking reason.

`finish` closes further input while retaining queued work. Continue bounded `process` calls until completed/partial or explicitly paused. During processing, incremental snapshots are exported at the configured new-qualified threshold or time interval and always use the same qualification, channel, dedup and suppression policy as the final export.

For a task estimated above 30–60 minutes, start one hourly progress report to `this_session` right after `create` and record its `schedule_id` in the checkpoint. Report the current deliverable/qualified/pending counts, the gap to the target, elapsed time, projected remaining time at the current pace, and blockers. Do not repeat unchanged numbers; cancel it when the batch finishes or is paused. A user who wants a separate report channel gets `new_once` instead.

Before scaling to the full quantity, run the first 10–15 companies under `per_company` and hold the pilot gate: export with `--export-key pilot`, build the readable copy, and require high-relevance ≥ 70%, channel coverage ≥ 90% and explainable mailbox-domain conflicts (the `说明` sheet carries the first two). Record the verdict in the checkpoint; fix the spec or sources instead of starting the full batch when it fails. Decide explicitly between extending the time limit and accepting a named shortfall.

Export after processing using default `xlsx`, `balanced`, `zh`: four tables with Chinese headers. CSV is optional on request. Only qualified, unsuppressed, deduplicated companies meeting the frozen channel policy count toward delivery. The workbook, snapshots and completion count share that policy; never change the denominator.

Produce the reading copy with `readable-export --input <export>.xlsx --output <readable>.xlsx` and deliver both: the readable workbook (15-column 名单 with A/B/C ratings and customer nature, plus 来源 and 说明) and the original export as the evidence file. The command is offline and never re-fetches evidence.

Return the local Excel link and quality report with discovered, matched, contactable, excluded, uncertain, evidence-missing and shortfall counts, plus the effective spec/rule/release versions. State that public channels have source evidence but actual delivery has not been tested. If fewer than requested qualify, deliver the available results and name the remaining gap; do not claim the full batch or an 8-hour service level was proven. Report snapshot time separately from latest progress. A small live smoke test is distinct from independent human quality acceptance or a completed 200-company run.

`finish` and `export` also write `data/skill-v2/reports/run-<id>.json` (same object as `manifest.run_report`). End the delivery message with its `summary_text` verbatim: `总用时 X；总 token Y`, or `总 token 未取到（运行环境未提供…）` when the runtime published no `B2B_TOKEN_USAGE_JSON`. Never substitute the estimate for a measured token count.

## Live results page

When the user wants to watch a run or browse the list themselves, start `live --run RUN` through the controller. It writes one committed-state projection inside the managed artifact directory and serves a short-lived page bound only to `127.0.0.1` with a random per-process token. The command is foreground, exits on inactivity or Ctrl+C, never collects, never changes a run, never exports by itself and never opens a browser unless the user passes `--open`. Use `--rebuild-only` to refresh the saved page without serving.

The page shows the frozen target, admitted, deliverable, pending, shortfall, real status and observation time with searchable, filterable evidence. Treat it as a read-only view: deliverable counts and exports come from the same core selection. Never treat the projection file as an authority, never copy contacts from it into messages automatically, and never claim that a page refresh proves the run is still alive. Pending enterprises are not deliverable and do not enter the formal export.

## Saved runs and administration

Use `list` to find a specifically requested saved run and `status` to inspect it, its frozen policy, missing items and versioned metrics. `suppressions list/add/remove`, `delete-company`, and `maintenance` provide the former workbench administration; use changes only within the user's request. Legacy v1 runs keep their original qualification, channel, dedup and counting semantics; do not re-decide them with v2 conditions. Automatic retention runs on a database-backed throttle during commands. Legacy databases are archived separately and are not resumed.
