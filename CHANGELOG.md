# 版本记录

## v2.12.1 · 候选版

- Google Places 适配器改为通过系统代理访问固定端点。原 `safe_http` 按设计直连并忽略代理，在必须走代理访问外网的网络中，即使有 key 也会超时；现改用系统/环境代理。
- 新增限定于 `places:searchText` 的 `_google_places_post`：使用 `urllib.request.getproxies()` 读系统/环境代理，仍检查 robots.txt、用 certifi 证书、带明确 research UA、限制响应 2 MiB；没有密钥时仍在网络请求前拒绝。`discover all` 仍按 configured 跳过它。用无效测试 key 验证代理路径可到 Google 并收到 HTTP 400 “API key not valid”；实际调用仍需有效 `PROVIDER_CREDENTIAL_KEY`。
- 全量测试 607 passed；无新迁移（仍 `skill_v2_005`）。

## v2.12.0 · 候选版

增补中国大陆结构化发现来源。原 5 个来源只覆盖欧盟、美国、加拿大；现在注册表共 7 个。

### 新增

- `cantonfair365_suppliers`：广交会365 参展商搜索，按中文关键词找参展商（例如“折叠椅”）。保留展区、展位、期次和标签。
- `cantonfair365_products`：广交会365 展品搜索，按英文/中文关键词查展品后按 shopNo 聚合成一家展商（例如 “camping chair” 11 件展品 → 4 家店铺）。
- 两个来源都是 `entity` / `supplier`，`country_scope: CN`，在 `countries` 含 `CN` 的批次由 `discover all` 自动尝试；缺少行业或关键词会明确校验失败。公开 API 请求走 `safe_http`，robots 已核验允许；固定样本回放：132 条“折叠椅”中取 10 家、11 件 “camping chair” 展品聚合 4 家。
- 中文查询现在也会生成语言别名提示（`language_aliases`）；文档与 SKILL.md 更新了两条广交会命令示例。

### 边界

- 参展商/展位/展区是当届广交会365 平台展示线索，不是资质、产能或主营产品的证据；仍要官网逐字段取证和 `advance`。
- `--category` 对广交会来源只接受数字 categoryId；未引入新的数据库迁移（仍 `skill_v2_005`）。
- 未设置 `PROVIDER_CREDENTIAL_KEY` 时，`google_places` 为 configured=false，`discover all` 会跳过；没有绕过 key 或网页登录。
- 全量测试 605 passed（UTC PostgreSQL 临时库）。

## v2.11.0 · 候选版

按 GainVector《B2B Leads 多渠道企业发现与采购证据扩展规格 v1.0》落地 P0a/P0b 工程部分，公开渠道从 3 个扩到 5 个，并支持带出处的 CSV/XLSX 导入。

### 新增

- 来源注册表 `discovery-sources-1`：`brief` 的 `discovery_plan` 展示适用来源、目标角色、国家、检索词及当地语言别名、HS 提示、数据年份、页数预算和费用；`create` 冻结计划。`sources --run RUN` 分别区分 supported / configured / returned。
- 两个试点来源：`outdoor_retailer_buyers`（Outdoor Retailer 公开买家表，美国 + CAMP & HIKE 固定样本 76 行）和 `canada_importers`（加拿大政府 CID；2024 + 中国 + HS 940179 固定样本 45 家与 5 条整组统计）。同一批还新增 `import-table`：CSV / XLSX 导入、字段模板、行筛选、文件哈希、工作表、行定位与原始行；拒绝宏、公式和外部链接。
- 三种记录分流：`entity` 只进未核实候选池；`market_stat` 与 `event` 各存独立表，永不进入企业候选池或 discovered/qualified。`discover --list --kind entity|market_stat|event` 可分别查看。
- `eu_ted` 分开采购方 / 中标方并另存公告事件；`google_places` 优先稳定 place id 并保存 region；`eurostat_comext` 改产市场统计。
- 候选新增 `discovery_links`（≤20 个 `psc_...` id）。Company 入池时同事务写 `prospect_company_source_links`；导出追加「采购证据」「渠道贡献」以及有统计时的「市场统计」附表。
- 新迁移 `skill_v2_005`：新增来源元数据列、`prospect_market_stats`、`prospect_source_events`、`prospect_company_source_links` 和 `(run_id, source, source_ref)` 唯一约束；旧库有重复记录时拒绝迁移并保留原证据。

### 升级与限制

- 需重新冻结并安装 Skill 后才加载新命令；schema 从 `skill_v2_004` 升到 `skill_v2_005`。预迁移备份和回滚方式见 [实施记录](docs/IMPLEMENTATION-b2b-leads-multisource-v1.0.md)。
- 未指定 HS 时统计源跳过，**不再默认 HS 84**。`canada_importers` 必须有 `--hs` 与 `--partner`；加拿大年度名单不能证明具体 SKU、交易日期或当前采购意向。
- 来源行只是待核线索；官网逐字段证据、`advance` 和渠道规则都没有放宽。没有做 A/B 实测、P1/P2 渠道、跨源注册号匹配、发现游标续跑或自动 JS 渲染。
- 全量测试 599 passed（UTC PostgreSQL 临时库）。2.10.1 的 `contact_enrich` 行为未变。

## v2.10.1 · 候选版

- 同一家企业的 `phone` 支持多值：所有通过资格、格式、身份、时效校验的合格号码全部保留，按规范值排序、以换行分隔写入 `phone`，手机和业务电话都在内。字段状态为 `multiple`，原因 `multiple_numbers_listed`，不再记作待解冲突，也不再生成电话待办。
- 每个号码的证据仍通过 `phone_evidence_ids` 和证据明细逐一回查；屏蔽、无效、过期、主体不明的号码不列入。邮箱和办公/注册地址的未解同用途冲突仍保持原规则：主值留空，候选保留。
- 并入本机已有的中文国家证据规则 `b2b-policy-3-cn1`：CN 额外接受中文国名、省级行政区名和有地址边界的行政地名，避免把“市场”“城市”等普通词误当地名。研究规则版本升为 `b2b-policy-3-cn1`，补全规则仍为 `contact-1`。
- 覆盖率按 `phone` 非空统计。宁波 210 家存档回放中，A 级电话覆盖由 35/123 提升为 80/123（65.04%），仍未到 90% 目标；全部电话有值 110/210（52.38%）。

## v2.10.0 · 候选版

已有企业名单可以直接补全公开电话、邮箱和地址。研究新企业的流程继续使用原有命令，未设置 mode 的历史批次沿用原规则。

### 新增

- 用 `contact-enrich create` 导入 XLSX、UTF-8 CSV 或 JSON，保留文本 ID、业务分级与重复行。输入变化时可以对比新旧快照。
- 每个字段分别记录来源、用途、时效、主体依据和人工核验状态。未解决的同用途冲突保留候选，主值留空。办公地址和注册地址分开记录。
- 支持短联系页和中文网页编码，允许使用能证明归属的目录、协会、地图和登记页面。仅根据明确的独立来源升级印证状态。
- 可查看补查计划、暂停和继续任务。导出前检查输入行、证据引用和待补集合。输出五表 Excel、JSONL、运行清单和本地进度页。

### 升级与限制

- Python 3.12、PostgreSQL 16。沿用 `skill_v2_004`，本次没有新增数据库迁移。研究规则为 `b2b-policy-3`，补全规则为 `contact-1`。
- 旧安装需要重新冻结并安装才会加载新命令。升级前备份数据库和工件，记录原发布包 ID。旧版本只能继续处理原研究批次。
- `plan` 提供查询建议。外部搜索和授权页面取证仍需要 Agent 或使用者参与。未接入受限目录批量抓取，不自动拨号、发信或写入 CRM。
- 工程测试通过，实际业务覆盖目标尚未达成。公开记录不能证明电话接通或邮箱可投递。

[使用示例](README.md#contact-enrichment) · [证据和输入格式](skills/b2b-leads/references/contact-enrich.md) · [安装与恢复](INSTALLATION.md) · [查看版本差异](https://github.com/Benuuh/b2b-leads-skill/compare/v2.9.2...v2.10.0)
