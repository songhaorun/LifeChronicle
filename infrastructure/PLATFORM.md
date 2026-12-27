# R1-05 工作流、策略和缓存平台

本页的实机验收仅针对独占 kind 环境。合成策略、凭据及测试 Worker 禁止用于生产授权。

## 策略与缓存

从仓库根目录运行以下命令。使用空临时目录安装已锁定的 Linux amd64 工具。
需要 Python、PyYAML、OpenSSL、make、C 编译器及 TLS 开发头文件。

```bash
tools=$(mktemp -d)
python infrastructure/tests/platform/install.py "$tools"
PATH="$tools:$tools/valkey/src:$PATH" bash infrastructure/tests/platform/native.sh
```

测试生成一次性 CA、每个调用方独立证书、Bundle 签名密钥和缓存密码。
签名密钥只留在临时构建目录。按 Git SHA 标识 Bundle，发布前运行 Rego 测试
（覆盖率至少 95%），校验合法包并确认非信任签名和内容篡改都被拒绝。
回滚时使用上一个已验证提交的签名包和相应公钥，先验证再切换，禁止跳过验签。
当前探针每次生成新信任根，未提供跨发布版本的密钥管理。

调用方证书 CN 必须与 POST /v1/data/lc/decision/{account} 的 account 一致。
只处理合成动作 synthetic-probe。输入必须精确包含 schema=v1、action 和 zone。
公开、投影、私有分别使用 public、projection、private。输出 result 只包含
version=v1 和布尔 allow。仅显式 true 可以继续。不可用、超时、缺策略、
字段缺失、结构异常和版本不兼容均拒绝。投影失败时禁止发布。
只记录提交、调用方、操作、结果和拒绝类别，禁记请求体、密码或 Token。
HTTP 401 unauthorized 证明 API 拒绝，正常决策 false 单独检查。

业务探针按客户端配置设置过期时间，Query 只读 query:*，Control 与 Ingestion
各自读写 control:* 和 ingestion:*。只给 seed 写入测试样本的权限。
只允许易失缓存使用 allkeys-lru，短期安全协调须隔离且禁止淘汰。
缓存丢失后重新读取权威数据，身份、Nonce、限流或 ACK 无法核实时拒绝。
Chart 把 cacheTTLSeconds（1 至 86400 秒）渲染到 lc-cache-client。
部署工具把该值作为 CACHE_TTL_SECONDS 注入写入客户端，客户端执行 SET EX。
CI 读取实际主节点的 TTL。ACL 本身不能强制每次 SET 携带 TTL，未来写入方也需执行此契约。

## Temporal 探针

[官方 Chart 1.10.0](https://github.com/temporalio/helm-charts/tree/temporal-1.10.0/charts/temporal)
对应 [Server 1.33.0](https://github.com/temporalio/temporal/releases/tag/v1.33.0)。
候选 PostgreSQL v12 插件主 Schema 为 1.19，Visibility 为 1.15。
上线前需要对已有 PostgreSQL 17.10 验证迁移、隔离和备份恢复。
先备份两个库并迁移 Visibility，禁止直接回退已迁移的库。

在隔离测试环境中，探针要求本机回环地址 7233、lc-recovery 命名空间和
lc-recovery-v1 队列。进入 tests/platform/workflow 后执行 go build -o /tmp/lc-probe .
并分别运行 /tmp/lc-probe worker fixture、start、resume、verify 或 cancel，
每个子命令都需同一合成键作为末尾参数。用 recovery/ 加该键构成 Workflow ID。
verify 从服务器读取结果并重放 History。重复 ID 拒绝不等于外部操作恰好一次，
Activity 重试仍要求副作用接收端按业务键去重。

## 清理与回退

CI 只删除本次创建的 kind 集群。回退探针时按逆序撤销分支提交。
当前没有生产安装、数据库迁移或持久化业务变更。不要将回环结果计入
Kubernetes 网络隔离、持久化恢复或 R1-02 最终验收。

### 验收命令与边界

将安装目录加入 PATH，在仓库根目录构建独立 Worker 并执行回环恢复测试。

```bash
export PATH="$tools:$PATH"
(cd infrastructure/tests/platform/workflow && go build -mod=readonly -o "$tools/lc-probe" .)
bash infrastructure/tests/platform/recovery.sh
python infrastructure/temporal/render.py "$tools/temporal.tgz" local
```

恢复脚本在 127.0.0.1 启动 CLI 开发服务器。确认完成首个 Workflow Task 后停止
Worker，离线发送信号，重启服务器和 Worker，核对结果、兼容重放、故意不兼容
重放、重复 ID 和取消终态。负向重放预计产生 TMPRL1100。CLI 使用临时文件，
退出即清理。该结果不覆盖 CNPG 故障切换。

渲染器使用各环境 storage.yaml 的副本数和容量，输出至 lc-storage。
部署前需独立供应 temporal-login、temporal-visibility-login、
archive-workflows 及 backup-workflows 存储桶，配置数据库访问与服务间网络策略。
workflows-ca 只挂载公开 CA 证书。先验证数据库和角色就绪，再执行 Schema Job，
最后部署服务并创建 Namespace。禁止将未通过端到端测试的渲染结果应用到生产。

## 四环境交付

平台 Chart 依赖 R1-01 的两个服务账号和 R1-02 默认拒绝策略。使用
infrastructure/versions.yaml 与 environments/<环境>/platform.yaml 共同渲染。
policyRevision 指向签名包 Git 提交，credentialRevision 指向本次 Secret 版本。
更换签名材料和密码后必须更新对应注解并检查滚动结果。测试使用临时签名密钥，
正式发布需要独立受控签名服务和经评审的信任根。

- lc-control/lc-opa-control-platform 只包含 server.crt、server.key、ca.crt、
  verify.pem 和 bundle.tar.gz。业务数据库凭据不得加入此卷。将生产签名私钥留在集群外。
- lc-storage/lc-valkey-platform 包含 cache.crt、cache.key、ca.crt、users.acl 和
  replication.conf。后者通过只读 Secret 挂载，包含副本用户与密码，不写入 Git 或启动参数。
  使用 valkey/acl.py 从独立的 lc-query、lc-control-api、lc-ingestion 和 seed
  的 .password 文件生成 ACL。seed 只能为验收写入合成样本，正式写入方需另行登记。
- 四环境使用三主三副本 Valkey Cluster、AOF、独立 PVC。staging 和 production
  要求按主机硬反亲和，至少六个可调度节点。local 单节点仅验证进程和 Pod 故障。
  禁止将安全协调状态放入这套可淘汰缓存。探针运行的 TCP 就绪检查须配合实际
  签名决策、TLS PING 和读写验证。未来采集器应使用单独受限身份读取命中、过期、
  驱逐、内存、复制和客户端延迟指标。
- 变更前保留上一组经验证的 Bundle、公钥、ACL 和凭据版本。失败时恢复整个匹配集合，
  更新修订号触发滚动，重新跑 25 条 ACL。不得单独回退已撤销或泄漏的凭据。

## 集群初始化和故障切换

按 [Valkey Cluster](https://valkey.io/topics/cluster-tutorial/) 初始化全新空卷。
六个实例共享相同的 ACL 摘要，副本用户仅需 PING、PSYNC、REPLCONF。
节点间复制与集群总线启用 TLS。总线 16379 只允许同命名空间相同身份的节点互访。
客户端使用支持 MOVED/ASK 的集群驱动，以 lc-valkey.lc-storage.svc 为种子，
对重定向目标也使用受信根及服务证书名。单键访问不假设请求固定落在某一个 Pod。

首次建群使用独立运维身份。按 [验收脚本](tests/platform/failover.py) 的 bootstrap
流程让六个节点 MEET，确认六个不同的节点 ID 和每个节点看到的成员数。
分配 0–5460、5461–10921、10922–16383 给 0、1、5 号节点，分别由 2、3、4
号节点复制。已有卷必须先检查节点 ID、槽位和复制状态，不得重新分配或清空数据。
生产凭据需外部供应，禁止将测试管理员分配给应用。仅在 cluster_state 为 ok、
所有槽位已覆盖且复制链路正常后接入业务。异步复制仍有丢失最近写入的可能。

CI 先跑权限矩阵，随后缩容移除 5 号主节点，不发手工提升命令。要求 4 号副本
自动升主，原服务地址读回已有数据，权限复验通过。扩回六节点后核对原节点
使用同一 PVC 身份重新加入并成为副本。不可通过重新写入掩盖故障后的首次读取。
恢复失败时先停写和检查法定多数、网络、卷及槽位；禁止带数据直接降级至单实例。

## GitOps 验收

[同步脚本](scripts/platform_gitops.py) 在专属集群内先引导资源，然后由 Argo CD Core
接管。lc-platform 使用平台 Chart 与 local Values，workflows 使用固定版本的
Temporal Chart 渲染结果。更改上游版本或 Values 后，用已校验的 tgz 重新生成：

```bash
python infrastructure/temporal/render.py "$tools/temporal.tgz" local --runtime > infrastructure/temporal/local/runtime.yaml
```

CI 对比上游渲染对象与 Git 清单，差异即失败。仅接管运行时 Deployment、Service
和 ConfigMap，数据库、凭据、服务账号、Schema 与 Namespace 初始化 Job 由引导步骤管理。
禁止将 Secret 加入同步清单。两个应用都只允许修改登记名称的资源，逐轮核对
操作标识、完整 SHA、Synced、Healthy 和所有目标的身份。非 local 环境仅渲染。

## kind 恢复验收

仅由 Actions 对 OWNED 专属集群执行 tests/platform/durable.py。复用存储套件安装的
CNPG 版本和网络边界。测试生成同一临时根下的三张证书，分别挂载到
workflow-internode、workflow-frontend、workflow-client。Worker 不持有数据库密码。
主库和 Visibility 的 Schema Job 完成后逐库比对 schema_version。
确认首个 Workflow Task 已写入 History 后缩容 Worker，离线发送信号，替换 PostgreSQL
Pod 并逐个重启四个服务部署。恢复 Worker 后检查返回值、Activity 尝试次数和 History
重放。测试集群没有外部备份端点，独立备份与恢复演练仍待完成。

Kafka 和存储套件分别运行 scripts/cache_recovery.py。只在回环上监听的独立 Valkey
实例使用一次性、限前缀凭据。以实际读回的事件或控制库、ACK 库标记与快照证据生成
缓存摘要，替换 Pod 后确认 DBSIZE 为零，再读取权威数据并重建摘要。该检查不实现
业务身份判定、持久 ACK 协议或生产缓存填充服务。
