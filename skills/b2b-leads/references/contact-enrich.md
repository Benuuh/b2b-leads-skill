# 已选企业联系方式补全 · contact-1

仅当 capabilities.contact_enrich 存在时使用 contact-enrich。2.9.2 及此前控制器不认识此命令和 mode，禁止把新字段送给 create/advance。研究任务继续走原命令。混合任务先冻结选定名单，新增企业另建研究批次。禁止改业务评级、补造号码、还原遮盖值、发信或拨号。决策人和最佳时间本版不采。

## 可复现入口

从项目用 Python 3.12 执行 skills/b2b-leads/scripts/control.py。正式批次读取已准备好的 PostgreSQL 全局排除名单，批次文件在受管工件根的 contact_enrich 下。先执行 capabilities，确认已安装版本。示例均为合成数据，禁止联网。示例时间固定，超过 180 天会触发 stale。可运行 README 中使用当次时间的合成演示。

~~~json
{"mode":"contact_enrich","country_code":"CN","city":"示例市","fields":["phone","email","address"],"rows":[{"input_id":"007","company_name":"示例甲物流有限公司","business_grade":"A"}]}
~~~

~~~text
contact-enrich create --run sample --spec-json task.json
contact-enrich plan --run sample
contact-enrich process --run sample --input-json pages.json
contact-enrich pause --run sample
contact-enrich process --run sample --resume --input-json next.json
contact-enrich status --run sample
contact-enrich export --run sample
~~~

也可把 rows 换成 input_file（相对配置文件的 XLSX、UTF-8 CSV、JSON 行数组或含 rows 的对象），sheet 和 columns 如 {"input_id":"序号","business_grade":"级别","company_name":"企业名称"}。ID 用文本，缺失时依据文件哈希、表名、原行号生成。变更输入使用新 run 加 --previous 旧批次号生成 ID 差异。行内 country_code、city 优先。未证实的域名、别名、历史值只保留在输入，历史证据按下列页面合同导入。exclusions 用 type 和 value，支持 company/domain/phone/email。空名保留，禁止查询。

~~~json
{"pages":[{"input_id":"007","source_type":"directory","source_url":"https://example.org/list/7","source_family":"demo","html":"<article>会员名称：示例甲物流有限公司 业务邮箱 Ops@example.org</article>","collected_at":"2025-01-15T09:00:00+08:00"}]}
~~~

传入原页或同一卡片原文，带真实来源、时区时间和可复查定位。只用已允许公开访问的商务联系方式。不得传搜索摘要。没有 html 时，须显式添加 --fetch 并在该页设置 public_access 为 true 才能请求。不得批量抓取受限目录。以实际原文标明 published_at、locator、转载家族 source_family，独立来源必须分别给出 independence_basis。官网须用 website_url 和 website_basis 说明归属。别名为含 name、source_url、excerpt 的对象，原文须同时指明两种名称。用 recheck 指定额外复查字段，刷新同 URL 时换 operation_key。授权回访独立经 --reviews-json 导入，必须保留 record_id、input_id、field、purpose、normalized_value、verification_status、verified_at 和 authorized=true。未拨测不能声称接通，无人接听不代表无效。

## 取证顺序和边界

仅对确认 CN 的行使用中文策略。先复用时效内证据，官网有依据时查“企业全称 联系我们”、Contact、Offices、分支机构及英文页。无官网直接查目录。电话依次查“全称 城市 JCtrans 联系方式”、“全称 物流巴巴 电话”、“全称 搜航网”，邮箱优先官网和协会，办公地址优先官网和“城市 全称 高德地图”，注册地址查“全称 注册地址”、登记原文和天眼查、企查查公开详情。地图坐标不能证明实际办公。没有授权接口时只接收可复查的公开详情。登录、验证码、限流和拒访立即切换，遵守冷却。每家默认 10 个详情页，单一网址批内复用，A 级单源电话和邮箱/地址的未解冲突优先二次查证。按字段停止。

正例为同一详情卡的全称、业务电话或以有出处的英文名为标题的短卡，允许名称在中间，短于 200 字仍看身份和字段。反例包括关联客户、邻卡、其他分支、页脚建站商、平台客服、传真、猜测的区号、没有依据的音译、登记地冒充办公地。异常跳转加无关内容隔离，该公司继续。HTTP 成功或单一关键词均不足以证明归属。600 字、最少 50 家、三倍候选与业务资格筛选只适用于原研究流程。

每个值保留原文、规范值、用途、证据、采集和发布时间，状态独立记录格式、身份及核验。S1 是用途匹配的官方或登记原文，S2 是明确归属的目录、地图、协会和聚合条目，S3 仅供复核。禁止项先屏蔽，已失效项不阻断替代值。同一企业的电话有多个合格号码时全部保留：规范值排序、以换行分隔写入 `phone`，状态 `multiple`、原因 `multiple_numbers_listed`、下一步 `none`；不因号码多而留空。邮箱和地址的未解同用途冲突仍不选主值；转载不升级。超 180 天复查。分数按电话 45、邮箱 30、办公地址 25 加权，单 S2 取 0.6、S1 取 0.8、独立印证或人工核验取 1，部分字段按请求权重换算。注册地址不计办公分。

失败码包括 http_403、http_404、rate_limited、challenge、decode_failed、suspected_hijack、identity_ambiguous、no_public_value、budget_exhausted。导出前核对全量 ID、证据引用及待补集合。空结果保留状态和下一步，none 和 do_not_contact 不产生待办。公开覆盖、人工接通和主体确认分别报告，分母为零记 N/A。测试结果不能用作正式交付。
