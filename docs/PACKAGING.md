# 打包与分发

这份文档只定义 LPK 打包，不定义宿主机部署。

LPK v2 的包名、版本和本地化元数据以
`src/mihomo-dashboard-app/package.yml` 为准；应用路由、服务和 healthcheck
仍由相邻的 `lzc-manifest.yml` 定义。

构建需要本机 Docker、crane 和支持 tar 安全解包的 Python 3.12+；fetchproxy 的官方 Node 24 固定摘要镜像完整内嵌在 LPK 中，
安装时不依赖 Docker Hub 或懒猫镜像标签。当前构建目标为两台盒子使用的 linux/amd64。

构建前检查 Docker 本地镜像库能否按 Dockerfile 指定的摘要读取 linux/amd64 基础镜像。缺失或架构不符时，脚本先拉取该固定摘要并再次检查，以免只有 BuildKit 缓存时懒猫 CLI 导出失败。最终 LPK 仍须校验原始 OCI 层。

## 只出包

```bash
bash scripts/build_dashboard_release.sh
```

产物目录：

```text
output/release/<version>/
```

目录内容：

- `clash-verge-for-lc-<version>.lpk`
- `clash-verge-for-lc-<version>.lpk.sha256`
- `INSTALL.md`
- `build-info.txt`

构建脚本使用官方原始 OCI 层替换 CLI 本地导出层，并核对每层长度、摘要、解压后 diff ID 和完整 tar 内容，避免 CLI 2.0.9 的截断层问题。

## LPK 包含什么

- Web dashboard 静态资源
- fetchproxy 所需的固定摘要 Node 运行时镜像
- 懒猫 ingress 路由配置
- 同源订阅抓取代理 `fetchproxy`

## LPK 不包含什么

- `mihomo`
- `mihomo-verge-api`
- `mihomo-container-proxy`
- TUN、DNS、route bypass 等宿主机运行时配置

结论：`LPK` 只能完成“应用安装”，不能替代宿主机运行时部署。

## 宿主机运行时怎么部署

需要宿主机运行时：

```bash
MICROSERVER_HOST=rainierdev.heiyu.space \
MIHOMO_TUN_ENABLE=0 MIHOMO_DNS_ENABLE=0 \
bash scripts/deploy_microserver.sh --confirm
```

需要把 dashboard 直接装到当前 `lzc-cli` 选中的盒子：

```bash
MICROSERVER_HOST=rainierdev.heiyu.space \
LAZYCAT_BOX=rainierserver \
bash scripts/deploy_dashboard.sh --confirm
```
