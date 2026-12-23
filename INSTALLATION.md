# 安装与版本

当前源码 Skill/核心 `2.12.1`，schema `skill_v2_005`。候选构建，尚未完成生产验收。2.12.0 在 2.11.0 多来源基础上增补广交会365 参展商/展品两个中国大陆来源，注册发现源共 7 个；market_stat/event 分流、CSV/XLSX 带出处导入、discovery_links 来源-公司关联和可选导出附表沿用。2.12.1 让 Google Places 适配器通过系统代理访问固定端点（仍需 PROVIDER_CREDENTIAL_KEY）。升级前先备份数据库与工件目录，记录原 release_id。恢复到 2.9.2 时，先停止补全进程，备份独立工件和数据库，再选择已验证的旧发布。旧控制器只处理研究批次。安装位置由使用者指定，源码包不含业务资料。

准备好下方依赖后，在目标机器上从选定版本冻结安装。Git 标签标识源码版本，本地安装器另行计算发布包的内容哈希。

```powershell
.\.venv\Scripts\python.exe scripts/skill_release.py --root <本仓库检出> --destination <Skill 安装目录>
```

安装器把 `VERSION`、Skill 和核心打进 `.runtime/skill-releases/<release_id>`，不复制 `.env` 或业务数据。已安装入口是目标目录的 `scripts/control.py`。`capabilities` 在开发检出上 `installed=false`；装好后应看到 `skill_version` 与 `core_version` 均为 `2.12.1`，`installed=true`，且 `release_id` 等于该冻结目录。

需要 Python 3.12 和 PostgreSQL 16，连接配置使用自己的本地环境。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.lock
.\.venv\Scripts\python.exe -m pip install --no-deps -e backend
```

将 `.env.example` 复制为本地 `.env` 并填写自己的 PostgreSQL 连接参数，然后执行：

```powershell
.\.venv\Scripts\python.exe scripts/b2b_leads.py capabilities
.\.venv\Scripts\python.exe scripts/b2b_leads.py prepare
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/install-b2b-leads.ps1
```

### 密钥（spec b2b-leads-2.6 §3.5：宁可起不来，不要跑一半崩）

| 密钥 | 必填 | 缺失行为 |
| --- | --- | --- |
| `PROSPECT_SOURCE_RAW_ENVELOPE_SECRET` | 生产必填 | 生产拒绝启动；开发降级明文存信封并打 `dev-insecure` 标记 |
| `PROSPECT_CURSOR_SECRET` | 可选（S13 预埋，生成不用） | 不分页可不配；一旦配置，长度必须 ≥32 字节，否则启动即拒 |
| `PROVIDER_CREDENTIAL_KEY` | 接入付费源后必填 | 当前 `paid_sources=0`，状态 `n/a` |

密钥相互独立，不得混用。`capabilities` 输出 `secrets` 字段报告三者状态；
除 `capabilities` / `validate-input` / `stage-draft` 外，任何命令启动前都会校验，
生产缺信封密钥直接报 `SECRETS_MISSING`，不做半截执行。

安装器按当前源码生成独立发布标识；机器上的源码路径、业务数据库与安装目标由使用者配置。使用已安装 Skill 的 `scripts/control.py` 入口执行研究。

测试：`.venv/Scripts/python.exe -m pytest backend/tests -q`。数据库测试使用临时独立库，需要创建测试库权限；跳过不算验收通过。

2.12.1 的用法与限制见 [版本记录](CHANGELOG.md)、[多渠道发现实施记录](docs/IMPLEMENTATION-b2b-leads-multisource-v1.0.md) 和 [联系方式补全](skills/b2b-leads/references/contact-enrich.md)。升级前记录旧安装的 release_id 并备份数据库和工件目录。旧版无法读取新建的补全批次。恢复已验证的本地发布可使用安装器的 -Release 参数。

历史运行效率实施、受控基准及已知边界见 [实施记录](docs/IMPLEMENTATION-runtime-efficiency-v2.6.md)，规范见 [优化 spec](docs/specs/SPEC-runtime-efficiency-v2.6.md)。这些基准来自固定 replay，不代表真实 200 家任务的交付时效已达标。
