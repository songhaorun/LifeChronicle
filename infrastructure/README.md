# R1-01 环境与 GitOps 基座

[部署规范](../docs/operations/infrastructure-deployment-spec.md) §2–5、12–14
是候选基线。这里仅实现 ARC-017 的环境与同步部分。所有命令从仓库根执行。
Cloud 先执行 `source .tools/activate-cloud.sh`，只运行静态检查。Cloud 缺少
systemd 委派，禁止在此建群或调整宿主权限。

## 配置和边界

[版本锁](versions.yaml) 记录直接管理的版本、镜像索引 digest 和 Linux amd64 下载哈希。
Kubernetes minimum/maximum 是本轮目标，verified 仅记录有运行证据的版本。
Chart.yaml 必须与锁一致。kind 节点内部的系统制品由节点镜像整体锁定。
formatMajors 是后续工作包的候选兼容边界，尚未部署或验证数据格式。
Argo CD Core 使用官方固定清单，运行时核验 SHA-256、修正集群角色绑定的命名空间，
并固定 Redis 7.2 补丁版本与两种控制面镜像。不安装 UI、Ingress 或公网服务。

| Values | 发行版 | 存储 | 拓扑 |
| --- | --- | --- | --- |
| local | kind | 临时 | 单节点 |
| development | k3s | 持久 | 单节点 |
| staging | Kubernetes | 持久 | 多节点 HA |
| production | Kubernetes | 持久 | 多节点 HA |

四环境共用一个 Chart，标签记录环境意图。这里只为 local 创建集群。
其余环境仅渲染，不创建节点、卷或业务副本。十个 Namespace 使用 wave -20，
双向默认拒绝策略使用 -10。先应用同一 Chart 建立边界，再安装控制面并等待
CRD Established 和各工作负载 rollout，最后交给 root Application 按 Git SHA 管理。
后续安全、Operator、存储、平台、观测、初始化和服务按规范 §12 另行接入。
保留双向默认拒绝。仅为 lc-gitops 中指定组件增加启动所需的 DNS、集群 API、
Redis、repo-server 和 Git HTTPS 出站规则。按专属 kind 集群的 IPv4 地址与
运行时 github.com 的公网 IPv4 地址生成 /32 规则，解析失败则停止。
repo-server 通过 hostAliases 使用同批地址，保留 HTTPS 主机验证，在首次同步前
从 Pod 执行 git ls-remote。若 Git 地址变更，重新运行引导以刷新地址，勿放开全网。
CIDR 规则无法区分同一地址上的不同仓库。实际安全隔离及正反向测试属于 R1-02。
不要将此引导直接用于共享或生产集群。

## 运行和回滚

需要 Python 3、PyYAML 6.0.3、PowerShell 7、Git 和锁定版本的 Helm。
Linux x86_64 可用以下命令安装校验过的工具到独立目录并执行 INF-C001/C002。

```bash
python infrastructure/scripts/foundation.py install .tools/r1-bin
export PATH="$PWD/.tools/r1-bin:$PATH"
python infrastructure/tests/check.py
```

真实验收使用 [独立工作流](../.github/workflows/r1-01.yml)。PR 检出 head SHA，
手动调度使用所选提交。工作流进入默认分支后才能从 Actions 界面手动调度。
Git 必须能匿名读取已推送的开发提交。禁止传入私有凭据。仅在具有本地 Docker
和 kind 所需委派能力的独立开发机上，可复现如下。

```powershell
pwsh -File infrastructure/scripts/rebuild-local.ps1 -Name lc-r1-demo
```

同名再次执行复用该专属集群，重新导出独立 kubeconfig。禁止选择他人的集群名。
检查节点 Ready、API /readyz、standard StorageClass 和两个独立同步操作。
每次强制刷新后核对指定提交、Synced、Healthy 和 20 个对象同步状态。
成功报告位于 `.tools/lc-r1-demo/smoke.json`。kubeconfig 留在同目录，仅限本机。
失败先看 Actions 的脱敏状态，禁止上传 kubeconfig、Secret 或完整控制器日志。
CI 总是尝试清理本次创建的专属集群。开发机删除是独立的显式操作。

```powershell
kind delete cluster --name lc-r1-demo --kubeconfig .tools/lc-r1-demo/config
```

回滚时删除专属临时集群，回退引导提交。没有业务数据迁移。
升级须单独评审 release note、镜像与许可证，按规范完成 staging、备份恢复和回退演练。
本检查不覆盖 INF-C005 至 C017 或阶段 1 总门禁。

Core 无 API Server 负责初始化签名设置。脚本只在缺失时用随机值初始化
`server.secretkey`，通过 Linux 标准输入写入，禁用 in-cluster 时停止。
本地重建需 Linux 或 WSL。受限项目仅允许本仓库、集群内部目标、lc-* 命名空间、
Namespace 和 NetworkPolicy。失败诊断只在本次 Actions 专属集群读取 lc-root，
最多打印五条单行 condition.message，每条上限 400 字符，过滤 URL、令牌及敏感字段。
