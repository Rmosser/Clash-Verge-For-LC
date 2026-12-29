# 文档索引

[项目说明](../README.md) · [用户指南](USER_GUIDE.md) · [仓库指引](../AGENTS.md)

- **Dashboard** 的安装、测试和构建见[质量指南](quality.md)。用户操作变化同步[Web 回归清单](CLASH_VERGE_WEB_SMOKE_CHECKLIST.md)。
- **Verge API 和宿主机** 见[运行契约](CURRENT_RUNTIME.md)、[脚本说明](../scripts/README.md)和[部署与恢复](HOST_NATIVE_RUNBOOK.md)。接口或默认值变更时同步测试、契约和手册。
- **网络** 先看[网络报告](LAZYCAT_NETWORK_REPORT.md)和[安全边界](SECURITY.md)。开发容器的显式代理见[容器代理指南](CONTAINER_PROXY_GUIDE.md)。
- **LPK** 见[打包与分发](PACKAGING.md)。包检查、安装和入口验证分开确认。
- **上游同步** 用 `bash scripts/sync_clash_verge_rev.sh --verify` 拉取固定版本，重放[补丁序列](../src/mihomo-dashboard-app/vendor-overlays/clash-verge-rev/series)并比对 vendor，再跑 Dashboard 全部检查。`--apply` 会替换 vendor。
- **文档检查** 用 `python3 -I -B scripts/check_docs.py --all`，范围见[文档检查规则](doc-sync-rules.json)。[Woodpecker](../.woodpecker/woodpecker-harness.yaml) 在 PR 和 main 推送时运行。

历史资料包括[设计文档](PRD.md)、[事故复盘](planning/)、[v2.5.2 迁移方案](plans/clash-verge-rev-v2.5.2-webport.md)和[已完成计划](exec-plans/completed/)。

NET-003 的双机发现、独立授权及维护流程见[应用出口接入与撤回](APP_EGRESS.md)。
