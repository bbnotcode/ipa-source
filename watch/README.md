# 上游变化监测

Cloudflare Worker `ipa-source-watch` 每 5 分钟读取 main 上的 apps.config.json，跳过 paused 条目。GitHub 项目检查最近返回的 5 条 Release 的 IPA 资产，One 检查订阅，AvPlay 检查下载链接。监测只提供刷新信号，完整的版本选择、下载、校验和发布由 refresh.yml 中的 update.py 负责。旧 Release 的变动可能要等全量检查。

首次建立基线或发现变化时，同一轮只触发一次 main 上的 refresh.yml。上游暂时不可用时保留上次观察值。任务运行中或排队不足 20 分钟时等待下轮，派发被拒绝时不保存新基线。90 分钟没有成功运行时补发，连续补发间隔增至 120、180、240 分钟，成功后恢复。GitHub 每小时第 23 分钟的独立计划和手动入口继续保留。

## KV 写入与运行日志

每轮检查都记录 Worker 日志。首次运行、派发刷新、监测名单变化、失败名单变化（含恢复）时保存状态。其余时间从上次写入起满 60 分钟才写一次心跳。连续运行且上游和任务都正常时，288 轮检查约写入 24 次，额外派发和故障变化另计。KV 的 watch-v1.result.at 是上次保存时间，最近一次检查时间请看日志，wroteKV 表示该轮是否写入。

上游请求使用手动处理重定向的模式，遇到 3xx 按失败处理，避免把授权头带到其他地址。

## 部署与检查

- 使用 Node.js 22 或更高版本执行 `node --test watch/watch.test.mjs`。将 watch.mjs 作为 ES module 部署到 Cloudflare Workers，保留现有绑定。仓库提交不会自动部署 Worker。
- 绑定独立 KV 命名空间到 STATE。将仅限本仓库、具有 Actions 读写权限的 GitHub fine-grained token 配为 Secret GITHUB_TOKEN。到期前替换。缺少令牌时跳过检查，令牌失效时检查会报错。
- 配置 Cron Trigger 为 `*/5 * * * *`。无需 HTTP 路由。查看 Worker 日志或 KV 的 watch-v1.result，核对检查时间、应用数、失败项和触发原因。对照 GitHub Actions 中的 workflow_dispatch 运行和 apps.json。
- 暂停监测只需停用该 Worker 的 Cron Trigger，不影响原有 GitHub 定时刷新。

设计参考 [Laincat 的自动更新说明](https://github.com/laincat/AltStore/blob/main/docs/maintenance/automation.md)。
