# B2B Leads 多渠道发现与采购证据扩展 · 实施记录

**v1.0 实施记录 · 2026-12-23 · 软件版本 2.12.1 候选版**

规范：GainVector《B2B Leads 多渠道企业发现与采购证据扩展规格 v1.0》
（工作区内部规范，不随本仓库发布）。本轮落地规范中的 P0a/P0b 工程部分：
来源注册表、三种记录分流、来源-公司关联、表格导入和两个试点模板。
没有购买数据、触发外联或写 CRM。

## 1. 已落地

| 规范位置 | 实现 |
| --- | --- |
| §5.1 规划 | `backend/app/discovery/registry.py` 的 `discovery-sources-1` 是唯一静态注册表：来源 id、record_kind、角色、国家范围、凭据、费用、必需参数。`brief` 新增 `discovery_plan` 和「发现渠道计划」段落；`create` 把计划冻结在 `run.plan_json['discovery']`。 |
| §5.2 导入 | `import-table` 支持 CSV / XLSX。必须有来源网址、带时区采集时间、筛选条件、文件哈希、工作表和稳定行定位；保存原表头、原行和模板。拒绝宏、公式和外部链接。网页表头变了报 `source_parse_error`。 |
| §5.3 分流 | `entity` → `prospect_source_candidates` 未核实池；`market_stat` → `prospect_market_stats`（永不进入企业池）；`event` → `prospect_source_events`（公告及各方角色）。`discover --list --kind entity\|market_stat\|event`。 |
| §5.4 识别主体 | 来源记录以 `(run_id, source, source_ref)` 联合唯一；同源优先原标识，否则以数据集版本、查询范围、主体、地点、角色生成稳定 sha256 标识。原行保存在信封（`--explain --yes` 解密）。 |
| §5.5 取证与入池 | 候选可带 `discovery_links: ["psc_..."]`（≤20）；`_complete` 创建 Company 的同一事务插入 `prospect_company_source_links`。链接只做出处，不改资格。`delete-company` 同时清理链接。 |
| §5.6 导出 | 有链接的企业导出自动追加「采购证据」「渠道贡献」；有统计时再加「市场统计」。原有 Companies / Contacts / Sources / Manifest 不变。 |
| §5.7 失败与恢复 | 结果记在 `run.stats_json['discovery']['outcomes']`：`ok` / `empty` / `error`，含 `query_hash`、参数、返回/入库/重复数、失败码。失败码新增 `source_rate_limited`、`source_access_denied`、`source_validation_error`。同一查询重放由唯一约束和去重短路，入库数为 0，不翻倍计数。 |
| §3.A 美国试点 | `outdoor_retailer_buyers` 解析 Outdoor Retailer 公开 HTML 表；固定样本 339 条数据行，`USA + CAMP & HIKE` 76 条，与 2026-12-23 页面一致。保留原表头（含页面的 `CORE CATEORY` 拼写）、原行、城市、州、类别。 |
| §3.B 加拿大试点 | `canada_importers` 解析加拿大政府 CID 页面。2024 + 中国 + HS 940179 固定样本：45 家实体、5 条 market_stat（45 家、175,153,000 加元、80.47%、整组 217,653,000、总进口 211,205,722）。单家采购额留空，不推断具体 SKU、最近交易或当前意向。 |
| §2 现有源 | `eurostat_comext` 改产 market_stat，未指定 HS 时跳过、取消默认 HS 84；`eu_ted` 分 buyer/supplier 并另存 event；`google_places` 优先稳定 `places.id`，补 region。 |
| §5.1 状态口径 | `sources --run RUN` 分别给 supported / configured / returned；`returned` 只看该批次最近一次 outcome。`discover all` 跳过不适用、缺参数、缺凭据的来源并在 `skipped` 写明。 |

## 2. 命令速查

```bash
control.py brief --spec-json spec.json          # 看 discovery_plan
control.py discover --run RUN --plan            # frozen + live 来源状态
control.py sources --run RUN                    # supported / configured / returned
control.py discover --run RUN --source outdoor_retailer_buyers --category "CAMP & HIKE"
control.py discover --run RUN --source canada_importers --hs 940179 --partner CN --year 2024
control.py discover --run RUN --source eu_ted --limit 200
control.py discover --run RUN --source all --hs 940179 --partner CN
control.py discover --run RUN --list --kind market_stat
control.py import-table --run RUN --file us.csv --source outdoor_retailer_buyers \
  --source-url https://outdoorretailer.com/retailers-of-interest/ \
  --collected-at 2026-12-23T13:18:54Z \
  --filter "COUNTRY=USA;CORE CATEORY=CAMP & HIKE"
```

`import-table` 的 `--filter` 写成 `COLUMN=v1|v2;COLUMN2=v` 时同时做精确行筛选；不含
`=` 的自由文本只作为筛选条件留档。`--template` 内置
`outdoor_retailer_buyers` / `canada_importers`；其他表用 `--mapping` JSON（字段到列名，
至少 `name`）。`--hs` / `--partner` / `--year` 写入行字段，供采购证据导出使用。

## 3. 数据库与迁移

`skill_v2_005`（增量，可反复执行）：

- 给 `prospect_source_candidates` 增加 `record_kind`、`role`、`region`、`identity_key`、
  `source_url`、`collected_at`、`dataset_version`、`query_hash`、`fields_json` 和
  `(run_id, source, source_ref)` 唯一约束。
- 新建 `prospect_market_stats`、`prospect_source_events`、`prospect_company_source_links`。
- 迁移前先查重：若旧库已有重复三元组，抛 `MIGRATION_BLOCKED` 并保留原证据，不自动删除。
- 旧的三条 Eurostat 待核候选仍保留，不重写历史批次。

升级前先备份数据库和工件目录（`scripts/backup_restore.py backup`），再执行
`python scripts/b2b_leads.py prepare` 完成 004→005 的升级。

回滚：这个版本新增列和表，旧控制器不会读取它们；要回到 2.10.1，请停止进程并
用 `skill_release.install(... --release <旧 release_id>)` 重新激活已验证的旧发布；不要
对在用库做破坏性降级。若旧代码与新 schema 不兼容，用
`scripts/backup_restore.py restore --source <备份> --target-database <新库> --target-artifacts <新目录>`
在隔离库核对记录数和文件哈希后再切换；禁止覆盖在用业务库。

## 4. 验证

- 全量 pytest：599 passed（UTC PostgreSQL 测试库；需设 `PGTZ=UTC`，避免会话时区
  影响 ISO 时间字符串比较的历史用例）。
- 新增 `backend/tests/test_discovery_multisource.py`：注册表/计划、两套固定样本回放、
  分流计数、无 HS 跳过、来源状态三项、TED 角色与事件、CSV 导入/幂等/出处校验、
  XLSX 公式拒绝、重复表头、关联与导出可选表、004→005 迁移。
- 固定样本在 `backend/tests/fixtures/multisource/`：美国 HTML 339 行、美国 CSV 76 行、
  加拿大 HTML 45 家、加拿大 CSV 45 家。样本只含公开目录业务字段，不含联系方式。
- 真实网络小验证：`safe_http` 抓取 Outdoor Retailer 和加拿大 CID 页面均可解析；
  加拿大站 robots.txt 对原 User-Agent 返回 500，已把采集 UA 改为
  `Mozilla/5.0 (compatible; PublicB2BResearch/1.0; public business research; no login)`
  并重新验证 robots 允许 `/app/ixb/` 路径；仍不绕过任何 robots 或访问控制。

## 5. 本轮未做（留给后续）

- §6 的两国 A/B 实测与对照报告：需要真实执行两轮研究，本轮只提供可重复的回放与
  可选附表；文档中建议的验收门槛仍是门槛，不是实测结论。
- P1 / P2 渠道：行业协会、GeBIZ、ACRA、CPSC、ImportYeti、电商/商标/招聘等未接入。
- 跨源注册号/主体匹配、集团母子关系表：本轮只以来源记录 id 关联，跨源同名仍走原
  有人工复核流程。
- 发现源的游标断点续跑与页预算结算：本轮有 `query_hash` + 去重幂等；没有新的
  游标检查点或对共享页预算的自动扣费。
- 自动 JS 渲染、东南亚结构化来源仍不可用（`discovery_limitations` 原值未改）。

## 6. 2.12.0 增补：中国大陆来源（广交会365）

原 5 个来源（欧盟、美国、加拿大）不含中国大陆企业；2.12.0 增补两个
中国大陆公开来源，总数 7 个：

| 来源 id | 入口 | 输出 |
| --- | --- | --- |
| `cantonfair365_suppliers` | 广交会365 参展商搜索 | 关键词 → 参展商 entity；中文关键词覆盖更好（“折叠椅”回放 132 条、取前 10 家） |
| `cantonfair365_products` | 广交会365 展品搜索 | 关键词 → 展品 → 按 shopNo 聚合成展商 entity；英文关键词覆盖更好（“camping chair”回放 11 件展品、4 家店铺） |

- 官方前端是 SPA，后端公开 JSON 接口
  `https://www.cantonfair.org.cn/appbuyerapi/exhibition/queryshop` 与
  `.../queryproduct`。适配器通过 `safe_http` POST，robots 已允许；请求需带
  `deviceid`、`cus-os-type: WEB`、`locale: zh-CN`。API 返回包括 shopNo、企业名、
  展区/展位/期次/标签（参商）或展品名/分类/原产省市（展品）。
- 两个来源 `country_scope: CN`，只对含 `CN` 的国家客群 `discover all` 自动适用；
  都需要行业或关键词，缺失报 `VALIDATION_ERROR`（`--hs` 不用于此源）。
  `--category` 仅接受广交会数字 categoryId。
- 同源同 shopNo 去重；展品多条聚合成一家，`fields` 保留
  `product_count` / `examples`（最多 5）/ `categories` / 原产省市；来源 URL 指向
  `https://365.cantonfair.org.cn/zh-CN/shops?id=<shopNo>`。
- 语义边界：参展商名录、展位/展区和标签是当届平台展示，不等于企业资质、
  产能或主要产品；仍要官网逐字段证据。`brief` 计划里 `country_scope: CN` 的
  两个来源会在 `countries: ["CN"]` 时显示 `applicable/ready`。
- 回放固定样本：`backend/tests/fixtures/multisource/cantonfair_suppliers_folding_chair.json`
  与 `cantonfair_products_camping_chair.json`（裁剪公开 API 返回字段，无联系方式）。
  新增测试 `backend/tests/test_discovery_cantonfair.py`。
- 未设置 `PROVIDER_CREDENTIAL_KEY` 时，`google_places` 为 configured=false；
  `discover all` 会把它列入 `skipped.credential_missing`，没有绕过 key 采集。

## 7. 2.12.1 增补：Google Places 经系统代理

- 原 `safe_http` 按设计固定公网 IP 直连并忽略代理，在必须通过代理访问外网的网络中，
  即使有 key 也会请求超时。现只为固定的 `places:searchText` 端点新增 `_google_places_post`。
- `_google_places_post` 经 `urllib.request` + `ProxyHandler(getproxies())` 请求，
  读取系统/环境代理；仍检查 robots.txt（404 = 允许）、certifi CA、research UA、
  2 MiB 上限和 30 秒时限；没有 key 时 `discover_google_places` 照旧在请求前拒绝。
  其他来源继续用 `safe_http`。
- 用无效测试 key 验证：代理路径可到 Google，Places API 返回 400 “API key not valid”。
  要实际调用还需有效的 `PROVIDER_CREDENTIAL_KEY`（Google Cloud → 启用 Places API (New) →
  Create API key → 写入本地 `.env`）。没有 key 时不伪造 configured=true。
- 覆盖边界：Google Places 对大陆商户覆盖有限；即使有 key，也只把它当补充来源，
  不能当中国主源。`--countries CN` 会把 `in CN` 拼进 textQuery，实际返回以 Google 为准。
