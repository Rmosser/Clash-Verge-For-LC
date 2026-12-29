# 应用出口接入与撤回

本仓负责 NET-003 的双机发现和单用途执行。协议由 SubHub 的 `contracts/egress/v1` 维护。脚本和主线构建不会启动接管。实际生效情况以逐机读回为准。

## 用户能看见什么

- 应用以安装包和主机分组。一个包的多次部署按部署库关联，不能按名字截断。只有平台容器的应用、离线应用、构建、宿主服务和未归属容器单列。历史 Compose 不证明运行，来源不完整时标缺口。
- 一项绑定只对应一台主机、一个安装代次、一项服务和一个用途。Space 和 Dev 分别登记。相同端口在两台机器上的角色可能不同。端口、监听和代理设置只能证明配置，不能证明公网出口。
- `probe` 只允许人工选已登记端点，固定 HTTPS 目标并核验证书。回显在本机转换成私有标识，十分钟到期。固定身份另与现有应用守卫核对。这里只证明该端点的探针，不能代替业务路径、App 体验或任务成功。
- 已有共享监听不会随绑定变化。新增桥、切换共享线路、修改内核、家庭网关或 DNS 均不在执行面。`listeners.py` 只提供离线完整合并、校验及故障演练。

## 隔离复现

在独立私有测试目录运行。设定本项目临时目录后运行 `bash scripts/test.sh`。可另用有本地 OpenSSH 的隔离测试机运行 `python3 -I -B scripts/egress_ssh_drill.py --scratch "$TMPDIR"`，使用一次性身份及已连接本机套接字，禁止连接真实主机。

```sh
R="$TMPDIR/synthetic-a"
python3 -I -B scripts/egress_fixture.py "$R" --count 315 --revision 7 --host a --port 18443
python3 -I -B infra/microserver/egress-host.py --root "$R" discover --fixture "$R/facts.json"
```

换独立目录和主机 b 可组成 420 个应用、630 个安装。与测试 SubHub 联调时在测试根放测试 CA 的 `test-ca.pem`，只用测试授权及回环 HTTPS 服务。将 discover 换为 run 运行一个周期，附加 `--observe` 只发观测。模拟设置读回只用于隔离测试。

## 准入与安装

1. 先确认窗口、排空作业并核验原包、数据和恢复点。对照主机身份、服务、实际代理与例外、原生设置、共享监听和桥、原有管理覆盖及原包覆盖。保留现有管理通道，任一不符即停止。包内未知覆盖或已有外部覆盖拒绝改写。
2. 在运维端用已审查的 SubHub 工作树及其 Python 依赖执行 `python3 -I -B scripts/egress_bundle.py "$PLAN" "$NEW_DIR" --contracts "$SCHEMAS"`。私有 JSON 输入仅限操作者，保存在授权目录内。字段为 host（space 或 dev）、generation、profileRevision、catalog（包名到 appRef 和 boundary）、pins（已复核的固定监听规范摘要）、apps。每项应用按 appRef 登记 manifest 与 lpk 本地路径、manifestDigest、packageDigest 和 generation。Dev 另需 address（Space 既有内网地址），可附 buildManifest。核验 LPK、版本、元数据及声明摘要，固定各用途原有选择。真实登记文件禁止提交。
3. 所有远程写入均由发布负责人在放行后通过 `bash scripts/egress_remote.sh --confirm "$HOST" "$OP"` 及该操作的指定参数执行。install 接收上步新目录中的 registry.json，独占新安装，enroll 在主机本地生成独立凭据、SQLite 和基线文件。verify 复核代码，status 核对未交付及阻塞数，discover 仅读回本地库存。未启用任何定时器。
4. 专用身份仅在 Dev 用 dev-key 生成。标准输入仅接受 Space 的 publicKey 和仓库固定 fingerprint，私钥留在 Dev。Space 在核对 OpenSSH 生效策略后经 relay-enable 读取 peer、address、devKey 和 registry。后者由 Dev 的 export-grants 经私有内存管道供给。仅追加一个限定来源、固定命令、禁终端与转发的受限公钥。单会话、单帧、固定内部路由、双向校验签名。两台主机都不增加监听。Space 由管理员在本机用 export-grants 和 export-dev-grants 管道直送 SubHub 私有登记入口。不得打印、重定向至日志或交给业务容器保存。
5. 针对每个有文件的安装用 plan 核对，再用 mount 写入单安装覆盖。两者都需要安装引用参数。由应用负责人部署并回读运行版本、挂载、代理和保护。配置只读挂入 `/run/net003`，独立事件目录可写挂入其下的 spool。检查六项独立部署锚和路径别名。DiscordMemo 仅回读原部署变量，Dev 未登记的用途保持原样。LC BackUp 需维持原有宿主网络和原生设置。课代表保留原媒体代理和固定身份守卫，额外候选只可经独立审批使用。
6. observe 发送库存及证据。维护用途由中心审批后，以 owner 操作传入 `安装引用.服务引用.用途引用` 和精确 releaseRef，限原端点等效接管或恢复。若提示 OWNER_READBACK_REQUIRED，等待对应应用在维护窗口重建或重新加载，用同一维护单再次核验。禁止代替原生所有者改设置。完成双机回读后才允许 schedule-on 启用用户级一次性服务和分钟定时器。自动轮询只可处理已授权 L3 绑定及恢复。

## 异常与恢复

- 断网后保留上次有效配置和有界待确认队列，只重发未签收结果。空白、不一致、撤销和超期时执行既有阻断规则。心跳不能延长库存或出口证明。未归属事件、队列溢出及无效样本标缺口。
- L3 先持久化用途级 .pending 屏障，再替换文件并核对状态。已绑定的作业继续使用原选择。新作业在提交和屏障清除前拒绝使用新修订。异常退出后复核事务、旧版本和文件身份，出现 recovery-required 时保留证据并停止自动覆盖，不删除屏障或手改日志。恢复发布使用新修订，避免回滚计数。
- 撤回前用 schedule-off 停止定时器并等本轮结束。先处理未决审批和回执，再按应用逆序排空，以 unmount 加安装引用移除本工具确实写入且未漂移的覆盖，恢复原包与数据。核对原生代理、启动状态、原监听、依赖和实际健康。
- 在中心撤回专用授权，Space 用 relay-revoke 禁用转递、等待当前有界会话结束并仅移除自己的公钥行。保留其他管理员变更。再次启用需核验归档并重新登记；不可复用已撤销的身份。
- upgrade 限相同登记，先验证候选及旧代码再原子更名，undo-upgrade 只接受唯一已验证的回退包。过渡文件或多份候选不明确时保留现场，按本机过渡记录核对两端摘要，禁止盲目重试。retire 仅在无定时器、覆盖、中继及在途记录时归档整个目录。私有恢复点遵守原主机权限，不上传仓库。
