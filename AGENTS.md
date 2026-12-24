# Clash Verge for LazyCat

Mihomo 在懒猫宿主机运行，Dashboard 提供 Web 控制台。见[文档索引](docs/index.md)、[运行契约](docs/CURRENT_RUNTIME.md)和[脚本说明](scripts/README.md)。

- 改 TUN、DNS、透明代理或容器出网前，先读[网络报告](docs/LAZYCAT_NETWORK_REPORT.md)，确认回退路径。默认保持 `MIHOMO_TUN_ENABLE=0`、`MIHOMO_DNS_ENABLE=0`。
- 按[安全边界](docs/SECURITY.md)，controller 仅监听微服 bridge 的 `172.18.0.1:9090`，不得暴露给 LAN/WAN。不要提交订阅、controller secret、私有配置、LPK 或运行态数据。
- 宿主机操作走脚本的主机与密钥校验，写入按脚本要求显式确认。CI 不接触真实订阅、凭据、节点配置或目标机，不使用 privileged、volume 或 Docker socket，不发布或部署。

`bash scripts/test.sh` 检查 API 和宿主机脚本。文档、Dashboard 和远端验证见[质量指南](docs/quality.md)。目标机状态须单独回读。
