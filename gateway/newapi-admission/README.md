# 测试网关并发扩展

在官方 NewAPI `v1.0.0-rc.51` 的固定提交
`c9c6da2786b6a0912215127e78e28fbc6650c85f` 上叠加本目录源码。
保留原生模型授权、分组、优先级、会话绑定、计费和重试规则；不导入其前端。
在原生选中渠道的同模型、同分组、同优先级候选中，仅把适配类型与模型映射一致的渠道视为可互换。
按共享池的进行中请求数 / 并发上限选择占用比例较低的池，同占用比例时沿用渠道权重随机选择。
选择和容量预占在同一把锁内完成，避免并发请求同时选中最后一个空位。
全部候选池繁忙时统一排队，任何候选池释放容量都可触发放行；不会仅因满载自动使用更低优先级或其他分组。
放行后再次核对渠道状态和资格，再同步原生上下文、上游凭据及实际渠道日志，整个响应结束或取消后释放。
准入失败不触发原生渠道封禁或生成重试；`/v1/models` 等元数据查询不占用模型容量。

## 范围和规则

- 面向本站当前的 HTTP 模型转发，包括 Chat、Responses、Claude、Embeddings、图片和音频的同步/流式 relay handler。
  不宣称已覆盖异步 Task Plugin 的后台任务执行周期或新增 WebSocket 功能。
- **单个网关进程**是容量的计数边界。多进程、多节点，以及同一上游账户在本站之外的消耗，
  不共用这里的内存计数；不能把本扩展作为分布式并发锁使用。
- 用户按原生账户编号计数，同一网站用户的多把 Key 共用上限。
  新配置默认个人并发为 0，即不设固定个人上限，允许使用空闲共享容量；正数是可选的个人硬上限。
  管理员可针对已关联的账户覆盖，单独填写 0 也表示不限制，留空继承默认。
  已保存的旧规则不会自动改写，管理员可在界面中把旧默认值改为 0。
- 管理员显式把共享上游账户额度的渠道归入一个容量池，不按域名猜测是否共享额度。
  同一渠道只能归入一个池，池内所有模型、Key 和用户共用预算；多 Key 渠道也合并计数。
- 按用户轮转放行，每个用户内部 FIFO；饱和容量池不阻塞其他用户在可用池中的请求。
  已开始的请求不抢占、不打断。
- 已经使用的会话绑定、指定渠道以及携带上游 `previous_response_id` / `conversation` 的请求不参与改派。
  新会话尚未绑定时可以按容量选首个渠道；允许的失败重试仍沿用原生策略。
  绑定范围仍为渠道；依赖单把上游 Key 保存状态的服务应使用单 Key 渠道，不能把多 Key 渠道的内部轮询当作密钥级会话保持。
- 默认最多排队 64 条、每用户 4 条、最长等候 5 秒，均可调整。
  排队上限 0 表示不排队。满队或到期返回 OpenAI 错误格式的 429 和 `Retry-After: 1`。
  启用后，未分配容量池的渠道返回 503，避免未配置的新渠道绕过预算。
- 等候期限在入队时确定。降低上限保留现有请求和队列，停止超限后的新增放行/入队；
  修改渠道归属、删除使用中的池或启停控制，需要相关进行中及排队请求先结束，否则返回 409。
- 控制参数和版本保存在网关自身数据库的 `options.MilvlgAdmissionV1`；写入成功后才发布，
  使用版本校验阻止旧页面覆盖配置。运行中计数和累计计数在网关重启后归零。
- 顶部排队数按请求去重，各池排队数统计可选择该池的候选请求，同一请求可能出现在多个池中。
  `counters.rerouted` 记录实际容量选择与原生初选渠道不同的次数。
- 网站在等待网关响应头和非流式响应正文期间监测调用者断开，及时关闭对应网关连接，
  防止已取消的排队请求后来被执行。流式响应沿用原有断连清理并持有容量到 handler 结束。

## 管理入口与权限

网站管理员：`GET/PUT /api/admin/api2api/admission`，界面位于 API → 网关管理 → 并发与排队。
网站将本地账户编号映射到已关联的原生账户，返回设置和运行统计，不返回密钥或管理凭据。
普通用户不可访问管理接口。网站设置不会覆盖不属于本站的原生用户单独上限。

网关内部接口：`GET/PUT /api/option/milvlg_admission`，沿用原生 Root 鉴权。
网关仍只监听回环，不新增公网管理入口。

## 构建与验证

源码来自 [官方固定版本](https://github.com/QuantumNous/new-api/releases/tag/v1.0.0-rc.51)，
遵循其 [AGPL-3.0 许可证](https://github.com/QuantumNous/new-api/blob/v1.0.0-rc.51/LICENSE)。
构建脚本校验源压缩包 SHA-256，从中恢复被修改的原文件，再应用源码覆盖和少量 hook，
可重复构建，并输出二进制 SHA-256。完整源码和工具链不提交到本站仓库。

```sh
uv run --offline --python .venv/bin/python python scripts/build_newapi_admission.py \
  --archive /path/to/official-rc51-source.tar.gz --go /path/to/go \
  --work-dir runtime-test/newapi-admission-build

uv run --offline --python .venv/bin/python python scripts/verify_api_admission.py \
  --binary runtime-test/newapi-admission-build/new-api-admission \
  --build-info runtime-test/newapi-admission-build/build.json \
  --output /private/tmp/mailapi-admission-verification.json
```

验证脚本只创建临时网站、独立网关及模拟上游，验证多 Key 用户上限、共享池、公平轮转、
队列边界和超时、流式保持与取消、跨池选择、取消个人上限、100 请求突发及重启恢复，不访问真实模型和正式数据。
构建同时运行原生渠道资格、分组、优先级、适配类型、映射与会话绑定的定向回归，并启用 race detector。
源码升级需重新核对 hook 和执行这些检查；不能直接把覆盖文件复制到任意 NewAPI 版本。

本模块的容量参数是同时进行中的请求数；RPM / TPM 仍由上游执行，不把未核实的套餐数字作为本地额度。
服务商限额归属、来源和待核实项见 [上游容量核查](../../docs/upstream-capacity-2026-11-27.md)。

## 内部成本计量桥接（测试版）

`GET/PUT /api/option/milvlg_cost_bridge` 沿用原生 Root 鉴权，只保存认证摘要，使用比较后更新。
只有本站持有加密内部凭据的请求可以绕开原生钱包计价，使用网站账户 Token／人民币上限；普通请求保持原行为。
Key 的权限、到期、原生用户身份及模型授权仍由网关校验。内部认证、追踪和已定价渠道标头在中间件中读取后删除，不传给上游。
配置不会自动开启；网站管理端确认启用后生效。仅同步／流式文本与 Embeddings 端点已接入，不包括异步任务或 WebSocket。

计价按原生结算日志中的实际渠道与网站捕获的不可变价格版本完成；未知用量或价格不当作零。核对日志不保存对话正文。
人民币上限账户仅允许本次已确认价格的兼容渠道，保留原生分组、优先级、协议、映射和会话边界。
网站和网关之间的配置意图先加密持久化，网络响应丢失可以重试恢复，切换时不截断进行中的调用。

```sh
uv run --offline --python .venv/bin/python python scripts/verify_api_costs.py \
  --binary runtime-test/newapi-cost-build/new-api-admission \
  --build-info runtime-test/newapi-cost-build/build.json \
  --output /private/tmp/mailapi-cost-verification.json
```

该脚本只启动一次性模拟服务商，不使用真实 Key、不产生模型费用。更多规则见[内部 API 设计](../../docs/api-provider-cost-plan-20261202.md)。
