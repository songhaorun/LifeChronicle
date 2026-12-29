# R1-01 环境与 GitOps 基座及 R1-02 安全基线

[部署规范](../docs/operations/infrastructure-deployment-spec.md) §2–5、7–8、12–14
是候选基线。这里实现 ARC-017 的环境、同步和安全基线。所有命令从仓库根执行。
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
安全控制器先于 Argo CD 启动。存储、平台、观测、初始化和服务由后续工作包接入。
保留双向默认拒绝。仅为 lc-gitops 中指定组件增加启动所需的 DNS、集群 API、
Redis、repo-server 和 Git HTTPS 出站规则。按专属 kind 集群的 IPv4 地址与
运行时 github.com 的公网 IPv4 地址生成 /32 规则，解析失败则停止。
repo-server 通过 hostAliases 使用同批地址，保留 HTTPS 主机验证，在首次同步前
从 Pod 执行 git ls-remote。若 Git 地址变更，重新运行引导以刷新地址，勿放开全网。
CIDR 规则无法区分同一地址上的不同仓库。CI 验证实际隔离及正反向连接。
不要将此引导直接用于共享或生产集群。

## 运行和回滚

需要 Python 3、PyYAML 6.0.3、PowerShell 7、Git 和锁定版本的 Helm。
Linux x86_64 可用以下命令安装校验过的工具到独立目录并执行 INF-C001/C002。

```bash
python infrastructure/scripts/foundation.py install .tools/r1-bin
export PATH="$PWD/.tools/r1-bin:$PATH"
python infrastructure/tests/check.py
python infrastructure/tests/test_security.py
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
每次强制刷新后核对指定提交、Synced、Healthy 和 渲染清单中全部对象的组、种类、命名空间、名称和同步状态，拒绝遗漏、重复、额外对象和漂移。
成功报告位于 `.tools/lc-r1-demo/smoke.json`。kubeconfig 留在同目录，仅限本机。
失败先看 Actions 的脱敏状态，禁止上传 kubeconfig、Secret 或完整控制器日志。
CI 总是尝试清理本次创建的专属集群。开发机删除是独立的显式操作。

```powershell
kind delete cluster --name lc-r1-demo --kubeconfig .tools/lc-r1-demo/config
```

回滚时删除专属临时集群，回退引导提交。没有业务数据迁移。
升级须单独评审 release note、镜像与许可证，按规范完成 staging、备份恢复和回退演练。
单独运行重建不会执行 CI 的故障注入和隔离夹具。

Core 无 API Server 负责初始化签名设置。脚本只在缺失时用随机值初始化
`server.secretkey`，通过 Linux 标准输入写入，禁用 in-cluster 时停止。
本地重建需 Linux 或 WSL。受限项目仅允许本仓库、集群内部目标、lc-* 命名空间、
Namespace、ServiceAccount 和 NetworkPolicy。失败诊断只在本次 Actions 专属集群读取 lc-root，
最多打印五条单行 condition.message，每条上限 400 字符，过滤 URL、令牌及敏感字段。

## R1-02 身份与访问

[矩阵](helm/lifechronicle/matrix.yaml) 的键是 ServiceAccount，zone 加 lc- 为落点。
grants 的键选择 TCP 对端，值是服务端 Scope。port 是 Pod 端口，dns 单独放行
CoreDNS TCP/UDP 53。rbac 为空表示没有业务 API 权限。无 grants 的端点只接受列出的
入站连接。端口和角色均为隔离验收配置，上线前须与原生组件注册信息核对。

| 主动身份 | 除 DNS 和 OTel 外的目标与权限 |
| --- | --- |
| lc-gateway | 接入提交、控制身份接口 |
| lc-ingestion | 身份与登记读取、OPA、ACK 专库读写、登记 Topic 生产、Series 前缀写、专用缓存 |
| lc-control-api | 控制库和专用缓存读写、OPA |
| lc-opa-control | 无，未开启 Bundle pull |
| lc-flink | 登记 Topic 消费、Registry 只读 |
| lc-hot-sink | 热数据输入消费、ClickHouse 插入 |
| lc-lake-sink | 湖输入消费、Catalog 提交和湖前缀写 |
| lc-cold-query | Catalog 表与湖前缀只读、审计追加 |
| lc-projection | 派生输入读、OPA、Delay 入队、Snapshot 写 |
| lc-query | 身份、热库只读、冷查询、专用缓存前缀只读、OPA |
| lc-public-api | 独立 Snapshot 只读入口、OPA |

十个区使用 Kubernetes 1.34 Restricted，无豁免。例外须经安全评审，记录对象、理由、
补偿控制、责任人、到期时间和删除验证。不得修改集群系统区策略。
[准入策略](bootstrap/identity.yaml) 在专属 kind 禁用 default 身份、校验网络标签与
实际 SA 一致，禁止 lc- 业务身份挂入 API Token、未登记凭据卷或 Secret 环境变量。无标签只获默认拒绝。
创建 Pod、选择 SA、修改标签和挂载 Secret 都是受信任的部署权限，不授予业务或租户。
[NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/)
不控制节点本地流量，不能替代身份验证。固定的
[kindnetd](https://github.com/kubernetes-sigs/kind/blob/v0.30.0/images/kindnetd/cmd/kindnetd/main.go)
含网络策略控制器，初始化失败可放行。CI 每次均验证跨 Pod 实际连接，禁止仅检查对象存在。

引导负责准入、控制器、CRD、最小 RBAC 和运行时地址。Argo 负责 Chart 对象。
Core 缓存只需跨区读取 Namespace、SA、NetworkPolicy，变更限定为已声明名称。
首次创建和误删恢复重新运行引导。Redis 仅初始化容器使用投射 Token。
安全控制器仅允许 DNS 与 API 地址。CA 注入器只更新 cert-manager 的两个 Webhook。
安全控制器使用官方 Chart 生成的专属身份。只在 local 安装，禁用 ACME、Ingress、
集群密钥存储及反向推送。重建前置依赖包括 GitHub、GHCR、Quay 和 Docker Hub。

## 证书和凭据

[本地声明](operators/local.yaml) 通过自签根、命名空间 Issuer 给控制 API 签发 2 小时
DNS 证书，提前 30 分钟轮换密钥。根私钥只供签发，客户端仅获取根公钥。
CI 用 SAN 变更触发重签再恢复，核对密钥变化、计划续签时间、受信 DNS 名和未来时刻过期拒绝。
这不覆盖长时间等待定时器触发或根 CA 自动信任分发。按
[CA Issuer 注意事项](https://cert-manager.io/docs/configuration/ca/) 在根到期前先分发
双根信任，重发叶证书，验证新链并移除旧根。local 可直接销毁重建。
非本地环境须另行接入受管 PKI、短期应用凭据和生产 mTLS。

<a id="revoke"></a>
### 撤销与轮换

[ExternalSecret 接口](operators/credential.yaml) 定义 owner、consumer、scope、周期和撤销入口。
正式环境仅保留引用，由平台提供同名 lc-provider 外部 SecretStore，禁止应用 local.yaml
或回退本地数据。未配置外部提供方前不得发布。local 使用
[Kubernetes provider](https://external-secrets.io/latest/provider/kubernetes/)，
通过 TokenRequest 使用只能读取指定源的 lc-source-reader。首次随机初始化，重建复用。
业务消费者只读挂载目标卷，不读取 API。源与目标都随专属集群丢弃。

1. 责任人在密钥系统生成独立新值，旧值移入 previous，新值写入 active。禁止以参数、
   环境变量或日志传递密钥。等待 ExternalSecret Ready 和消费者实际重载。
2. 验证两代均可鉴权，随机诱饵失败。确认切换后清空 previous，等待重载，验证仅新值有效。
   窗口以重载确认划界，local 测试每次最多等待 160 秒，超时失败。
3. 疑似泄漏时跳过重叠，立即从服务端撤销、重新签发并复测。失败隔离消费者，
   不重新启用暴露值。CA 泄漏则替换根并清除原信任。不得把运行中 Secret 导出用于回滚。

## 验收边界与后续清单

[工作流](../.github/workflows/r1-01.yml) 使用 Ubuntu 专属集群和 OpenSSL。
[隔离夹具](tests/live.py) 用非 root TCP 监听器验证所有矩阵组合，独立外部测试 Pod
验证双向默认拒绝。测试不启用对外 Service。检查 [轮换](tests/rotation.py) 和当前测试
控制器日志、报告中的原值及 Base64 诱饵。[静态扫描](tests/privacy.py) 覆盖当前跟踪文件，
存在模式识别局限，不能证明历史提交、未来日志后端或外部系统安全。

执行 `python infrastructure/tests/acl.py --list` 查看原生用例。
专属集群使用 `python infrastructure/tests/acl.py --stage R1-04 --adapter infrastructure/tests/storage/adapter.py`，
按 Job 部署的服务加 `--endpoint` 分批执行。
适配器从 stdin 读单个 JSON 对象，字段为 stage、account、endpoint、operation。
在隔离集群内按实际工作负载身份用合成数据请求真实服务，退出码 0 且 stdout 仅输出
`allow` 或 `deny`。后者必须有原生授权拒绝证据。连接失败、缺少凭据、超时或其他异常
必须返回非零。禁止在输出中携带敏感原值。适配器与原生审计证据须共同评审。

- [x] R1-03 [原生 ACL 28 例](https://github.com/songhaorun/LifeChronicle/actions/runs/50758327005/job/156631225389)验证 Kafka 登记 Topic、消费者组、生产/消费隔离和越权建 Topic。
- [x] R1-04 [存储原生 ACL 40 例](https://github.com/songhaorun/LifeChronicle/actions/runs/50771697589)覆盖两类 PostgreSQL 数据库、ClickHouse、Catalog 表、对象前缀及列表/删除限制。
- [x] R1-05 [原生 ACL 25 例](https://github.com/songhaorun/LifeChronicle/actions/runs/52132868036/job/161203586491)覆盖 OPA 的 15 条接口权限和 Valkey 的 10 条命令及前缀权限。详见[探针说明](PLATFORM.md)。
- [ ] 阶段 2 验证控制接口身份授权。
- [ ] R1-06/07 扫描实际观测后端并重跑全部真实网络路径和恢复检查。
- [ ] E10-01 冻结派生输入、队列和快照协议，验证写入、读取、管理端点物理隔离。
  在此之前不得开放 Public。R1-02 保持未完成，依赖先后冲突由维护者评审。

## R1-03 事件与流处理平台

见[组件、Topic、权限、状态恢复与回滚说明](STREAMING.md)和
[独立工作流](../.github/workflows/r1-03.yml)。Cloud 在现有检查外执行以下命令，
首次检查会下载并校验上游 Chart 到 .tools/streaming。

```bash
python infrastructure/scripts/streaming.py check
python infrastructure/tests/streaming/contracts.py
python infrastructure/tests/streaming/test_probes.py
```

lc-flink-output 是 lc-processing 中独立的派生输出身份，允许 DNS、OTel 和登记 Kafka
派生通道写入。原 lc-flink 的生产拒绝用例保留。原生 Kafka 适配器在拒绝时还必须向
stderr 写出固定证据行 `deny:TopicAuthorizationException` 或 `deny:GroupAuthorizationException`。

## R1-04 控制库、热库与数据湖

[部署、身份矩阵、验证与回滚](STORAGE.md) · [集群工作流](../.github/workflows/r1-04.yml)。
存储测试使用专属集群和合成数据。R1-03 独立 SeaweedFS 恢复测试保留。

## R1-05 工作流、策略和缓存平台

[部署和回滚说明](PLATFORM.md) · [独立验收工作流](../.github/workflows/r1-05.yml)。
核对 lc-platform 和 workflows 的两次完整同步、六节点缓存切换与重加入、
Worker 离线后恢复、OPA 策略签名和原生权限。后续观测接入保留默认拒绝。
