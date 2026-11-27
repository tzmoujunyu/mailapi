# 上游容量核查与路由边界 — 2026-11-27

本轮只读检查正式环境的渠道元数据与资源名称/官网，没有修改正式代码、配置或数据，未发送真实模型请求。
测试版的路由演练使用本机模拟上游，不把模拟并发数迁入正式环境。

## 实际接入情况

正式网关当前有 4 个已启用渠道：KIMI、KIMI-2（`kimi-for-coding`）、Zhipu（`glm-4.7`）、XiaoMi（`mimo-v2.6-pro`）。
资源列表另有七七、NUWA、火山方舟、阿里百炼、米醋、硅基流动，这些名称未对应到当前网关中的渠道。
核查仅返回公开元数据；账号、密码和 API Key 未输出、未复制到测试版。

## 官方资料可确认的限额归属

| 服务商 | 本轮确认结果 | 接入时的处理 |
| --- | --- | --- |
| 硅基流动 | Rate Limit 按账户而非 Key 定义，指标随模型和账户条件变化。[官方说明](https://docs.siliconflow.cn/docs/userguide/faqs/rate-limit-and-upgradation) | 同账户多个 Key 不能直接叠加限额；从账户后台核对目标模型的实际值。 |
| 阿里百炼标准 API | 按主账号、模型合并，包含 RAM 子账号、业务空间、API Key；另有业务空间的独立配置。[官方说明](https://help.aliyun.com/zh/model-studio/rate-limit) | 同主账号共享账户预算，另核对空间限制；不能按 Key 数乘算容量。 |
| 火山方舟 | 同账号下每个基础模型有 RPM / TPM，依赖同模型的多个接入点共享模型限流。[开通管理](https://docs.volcengine.com/docs/ark/activation-management?lang=zh)、[常见问题](https://docs.volcengine.com/docs/ark/modelark-faq?lang=zh) | 核对账号、基础模型和接入点限额；不能把多个接入点或 Key 当作独立容量。 |
| NUWA | FAQ 表示没有统一的并发上限，遇到并发问题需联系服务方；未说明本站账户的模型专属容量及多 Key 独立性。[官方 FAQ](https://docs.nuwaapi.com/docs/faq/) | 标记实际数值待确认；“没有统一上限”不能解释为无限吞吐或每把 Key 独立。 |
| 七七 | 当前官网入口为 `https://api.key77qiqi.xyz`，本轮未取得可核实的公开限额规则。 | 从登录后的后台或服务方确认；不按 Key 数猜测。 |
| 米醋 | 不同分组的模型、倍率和调用条件不同，本轮未确认本站所用分组的固定并发/RPM/TPM。[模型与分组说明](https://docs.micuapi.ai/start/models) | 先核对账户所用分组、模型与具体限制。 |
| Kimi Coding | 官方概览提到最高 30 并发及滚动用量窗口，但不能据此确定本站套餐当前限额，也不能证明 KIMI 与 KIMI-2 是独立账户容量。[官方概览](https://www.kimi.com/resources/kimi-code-introduction) | 核对两个渠道所属套餐与账户；本轮不自动填入 30 或把两者相加。 |
| GLM Coding Plan | 官方 FAQ 提供滚动用量窗口说明；本轮未确认本站订阅的固定并发、RPM、TPM 数值。[官方 FAQ](https://docs.bigmodel.cn/cn/coding-plan/faq) | 核对订阅后台或服务方给出的实际值。 |
| Xiaomi Token Plan | 官网有 Token Plan 套餐及用量说明，本轮未核实本站套餐的固定并发、RPM、TPM。[官方入口](https://mimo.mi.com/docs/zh-CN/quick-start/faq/token-plan) | 核对套餐后台，不从 Credits 余额反推并发。 |

以上是公开规则与本项目接入现状的核对，不是对本站真实上游容量的压测。

## 管理员需要补齐的信息

每份拟接入的真实容量需确认：账号/套餐标识、可用模型和版本、同时请求上限、RPM、TPM，以及这些限制是否跨 Key、跨模型或跨接入点共享。
管理员在容量池界面显式归并共享预算的渠道；不同域名或不同 Key 均不自动代表独立容量。
建议将需单独观测和路由的 Key 配成各自渠道，再按真实共享关系归池。

本轮实现按并发容量调度，保留原生优先级、权重和会话规则；不将其他模型作为无提示的降级替代。
已有绑定会话和上游状态引用保持原渠道。多 Key 渠道内部的原生轮询不提供密钥级状态固定映射。
测试版尚未连接这些真实服务商；其 RPM / TPM 继续由上游执行，未确认数值不会自动写入任何真实配置。
