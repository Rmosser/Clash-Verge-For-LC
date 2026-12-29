# 质量验证

## 仓库与文档

```bash
python3 -I -B scripts/check_docs.py --all
bash scripts/test.sh
```

[仓库测试](../scripts/test.sh)无需安装 Dashboard 依赖，覆盖 shell 语法、Python 编译、Verge API 和核心更新器单测，以及部署、清理隔离、固定代理、快照回滚、重启恢复和 DNS 重探测。定向检查见[脚本说明](../scripts/README.md)。

## Dashboard

在仓库根目录用 Node.js 22.22.0 以上版本和固定的 pnpm 11.3.0 运行。

```bash
node -e 'const [a,b]=process.versions.node.split(".").map(Number); if (a<22||(a===22&&b<22)) process.exit(1)'
npm exec --yes --package=pnpm@11.3.0 -- pnpm --version
npm exec --yes --package=pnpm@11.3.0 -- pnpm --dir src/mihomo-dashboard-app install --frozen-lockfile
TZ=Asia/Shanghai npm exec --yes --package=pnpm@11.3.0 -- pnpm --dir src/mihomo-dashboard-app typecheck
TZ=Asia/Shanghai npm exec --yes --package=pnpm@11.3.0 -- pnpm --dir src/mihomo-dashboard-app test:unit
TZ=Asia/Shanghai npm exec --yes --package=pnpm@11.3.0 -- pnpm --dir src/mihomo-dashboard-app lint
NODE_OPTIONS=--max-old-space-size=3072 TZ=Asia/Shanghai npm exec --yes --package=pnpm@11.3.0 -- pnpm --dir src/mihomo-dashboard-app build
```

`build` 先执行 `tsc --noEmit`，成功后才执行 `vite build`。本地可单独运行 `typecheck` 快速定位问题。CI 只运行一次类型检查，由 `build` 负责。

## Smoke 与运行态回读

- `bash scripts/selfcheck.sh`：连接配置的微服主机，检查服务、controller、Verge API、DNS/TCP/HTTPS 和 TUN 绕行；需要 SSH 和远端 secret，不在 CI 中自动执行。
- [CLASH_VERGE_WEB_SMOKE_CHECKLIST.md](CLASH_VERGE_WEB_SMOKE_CHECKLIST.md)：需要浏览器/懒猫登录态的 Web 回归。
- 修改 TUN、DNS 或容器出网前，先读 [LAZYCAT_NETWORK_REPORT.md](LAZYCAT_NETWORK_REPORT.md)。

## CI

`.woodpecker/woodpecker-harness.yaml` 在面向 `main` 的 pull request 和 `main` push 上运行：

1. 文档入口检查、shell/Python 检查和 Python 单元测试；
2. 安装 dashboard 锁定依赖；
3. dashboard 单元测试、typecheck、ESLint 和生产构建。

`scripts/ci_pnpm_install.sh` 固定使用 pnpm 11.3.0，先探测只读 npm 缓存
`http://172.18.0.1:17893`（最多 5 秒）。Corepack 本身也从所选 registry 下载；
版本准备最多 60 秒，缓存安装最多 180 秒。探测、准备或安装失败时，回落
`https://registry.npmjs.org`，版本准备最多 60 秒、安装最多 600 秒；超时后最多
再给子进程 5 秒退出。单次请求超时 30 秒、重试一次，退避 1–2 秒。
缓存上游和公网回落均走开发机固定的 DMIT EB Fast IPv4 入口 `172.18.0.1:17896`。
两条路径都保留 `--frozen-lockfile`、完整性检查和原有生命周期脚本行为；
公网安装失败仍使 CI 失败。`CI_NPM_INSTALL` 日志记录路径和耗时，不把探测成功视作缓存命中。
普通 CI 无须宿主机挂载或凭据。

CI 依次执行 Dashboard 单测、lint 和构建。Vitest 最多并行处理两个测试文件。
构建时设置 `DASHBOARD_CI_BUILD=1`，限制 Terser 使用两个 worker，同时设置
`RAYON_NUM_THREADS=2` 和 `MALLOC_ARENA_MAX=2`，减少并行转换和分配器的内存压力。
常规本地和发布构建保持原有设置。需要复现 CI 时，给上面的 `test:unit` 加上
`--maxWorkers=2`，并仅在 `build` 命令前加上这三个环境变量。

若容器可读取 cgroup v2 的 `memory.peak`，每阶段结束打印该步骤自容器启动以来
的累计峰值（字节，含文件缓存）。这个值涵盖安装与此前阶段，不能相加。对比历史
记录时使用平台按相同周期采样的步骤数据，避免把采样峰值与内核峰值混用。

CI 镜像、插件 digest、内存约束和无 secret 边界以 workflow 为准；GitHub required check 和运行态 smoke 仍须分别实时核实。

NET-003 的双机发现、独立授权及维护流程见[应用出口接入与撤回](APP_EGRESS.md)。
