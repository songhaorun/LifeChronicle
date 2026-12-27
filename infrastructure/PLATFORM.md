# R1-05 合成探针操作说明

仅用于独占测试环境。工作包仍在开发，禁止用于生产授权。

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

缓存测试仅写入 60 秒合成值，Query 只读 query:*，Control 与 Ingestion
各自读写 control:* 和 ingestion:*。只给 seed 写入测试样本的权限。
只允许易失缓存使用 allkeys-lru，短期安全协调须隔离且禁止淘汰。
缓存丢失后重新读取权威数据，身份、Nonce、限流或 ACK 无法核实时拒绝。
ACL 中 SET 本身不强制 TTL，当前探针不能证明业务写入总带 TTL。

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

渲染器使用各环境 storage.yaml 的副本数和容量，输出至 lc-storage，尚未接入
GitOps 同步。部署前需独立供应 temporal-login、temporal-visibility-login、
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
- lc-storage/lc-valkey-platform 只包含 cache.crt、cache.key、ca.crt、users.acl。
  使用 valkey/acl.py 从独立的 lc-query、lc-control-api、lc-ingestion 和 seed
  的 .password 文件生成 ACL。seed 只能为验收写入合成样本，正式写入方需另行登记。
- local 和 development 重启后按空缓存处理。staging 和 production 启用 AOF 和
  独立 PVC。当前为单实例，故障后由 StatefulSet 重建，未实现多副本自动切换。
  禁止将安全协调状态放入这套可淘汰缓存。探针运行的 TCP 就绪检查须配合实际
  签名决策、TLS PING 和读写验证。未来采集器应使用单独受限身份读取命中、过期、
  驱逐、内存、复制和客户端延迟指标。
- 变更前保留上一组经验证的 Bundle、公钥、ACL 和凭据版本。失败时恢复整个匹配集合，
  更新修订号触发滚动，重新跑 25 条 ACL。不得单独回退已撤销或泄漏的凭据。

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
