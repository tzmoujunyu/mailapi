# 测试网关并发扩展

在官方 NewAPI `v1.0.0-rc.51` 的固定提交
`c9c6da2786b6a0912215127e78e28fbc6650c85f` 上叠加本目录源码。
不改上游选择、请求参数、模型名称、计费和原有重试策略；不导入其前端。
扩展在实际选中渠道后、发送请求前申请容量，整个响应结束或取消后释放。
准入失败不触发原生渠道封禁或生成重试；`/v1/models` 等元数据查询不占用模型容量。

## 范围和规则

- 面向本站当前的 HTTP 模型转发，包括 Chat、Responses、Claude、Embeddings、图片和音频的同步/流式 relay handler。
  不宣称已覆盖异步 Task Plugin 的后台任务执行周期或新增 WebSocket 功能。
- **单个网关进程**是容量的计数边界。多进程、多节点，以及同一上游账户在本站之外的消耗，
  不共用这里的内存计数；不能把本扩展作为分布式并发锁使用。
- 用户按原生账户编号计数，同一网站用户的多把 Key 共用上限。
  默认用户并发 4，管理员可针对已关联的账户覆盖；不自动提高个人上限。
- 管理员显式把共享上游账户额度的渠道归入一个容量池，不按域名猜测是否共享额度。
  同一渠道只能归入一个池，池内所有模型、Key 和用户共用预算；多 Key 渠道也合并计数。
- 按用户轮转放行，每个用户内部 FIFO；饱和容量池不阻塞其他用户在可用池中的请求。
  已开始的请求不抢占、不打断。
- 默认最多排队 64 条、每用户 4 条、最长等候 5 秒，均可调整。
  排队上限 0 表示不排队。满队或到期返回 OpenAI 错误格式的 429 和 `Retry-After: 1`。
  启用后，未分配容量池的渠道返回 503，避免未配置的新渠道绕过预算。
- 等候期限在入队时确定。降低上限保留现有请求和队列，停止超限后的新增放行/入队；
  修改渠道归属、删除使用中的池或启停控制，需要相关进行中及排队请求先结束，否则返回 409。
- 控制参数和版本保存在网关自身数据库的 `options.MilvlgAdmissionV1`；写入成功后才发布，
  使用版本校验阻止旧页面覆盖配置。运行中计数和累计计数在网关重启后归零。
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
构建脚本校验源压缩包 SHA-256，从中恢复三个被修改的原文件，再应用源码覆盖和少量 hook，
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
队列边界和超时、流式保持与取消、100 请求突发及重启恢复，不访问真实模型和正式数据。
源码升级需重新核对 hook 和执行这些检查；不能直接把覆盖文件复制到任意 NewAPI 版本。
