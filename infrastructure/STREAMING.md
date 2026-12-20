# R1-03 事件与流处理平台

基线见[部署规范 §5–8](../docs/operations/infrastructure-deployment-spec.md)、
[事件规范 §8](../docs/protocol/event-stream-spec.md)、
[ADR-004](../docs/adr/ADR-004-kafka-event-backbone.md) 和
[ADR-005](../docs/adr/ADR-005-flink-event-time-processing.md)。

## 组件与边界

[版本锁](versions.yaml) 的 streaming 段固定 Operator、Chart、CRD 存储版本和运行时。
使用 [Strimzi 兼容表](https://github.com/strimzi/strimzi-kafka-operator/blob/1.4.0/kafka-versions.yaml)
中的默认 Kafka。Operator 需要全量兼容映射，部署只选择一个版本。
[Apache Flink Kubernetes Operator](https://github.com/apache/flink-kubernetes-operator/tree/release-1.16.1)
使用上游 tag 归档内 Chart，部署 v2_2 原生 Application。Kubernetes 目标与 R1-01 一致。
只在独占 Ubuntu Runner 运行真实集群。Kafka 与 Flink 分别使用隔离节点及独立 Docker，
不互相争用内存。两个 Job 都从已有 PowerShell 引导重建，先验证根 Application 两次同步。
平台 CR 由 [stream_gitops.py](scripts/stream_gitops.py) 交给独立的受限项目。
操作只允许本仓库、指定区、对应 CR 类型和资源名。引导负责 CRD、控制器、权限和本地凭据。
禁止将 CI 私钥、Pod 日志、kubeconfig 或测试存储移到其他环境。

| 环境 | Broker 与 Controller | 数据盘 | Topic 分区 | HA 与状态 |
| --- | --- | --- | --- | --- |
| local | 各 3，单节点 | 每个 2Gi | 3 | 单 JM，独立 HTTPS S3 夹具 |
| development | 各 3，单节点 | 每个 10Gi | 3 | 单 JM，外部对象接口 |
| staging、production | 各 3，按角色跨节点硬反亲和 | 每个 100Gi | 12 | 双 JM，外部对象接口 |

非 local 仅做配置校验。lc-snapshot-ssd 必须由目标集群提供，先审查 IOPS、快照恢复、
容量、保留期、证书信任和外部密钥系统。不得直接发布合成 Job、CI 身份或测试桶。
生产容量值是评审起点。分区变化会改变局部顺序，禁止直接修改已有分区契约。

## Kafka

[Topic 声明](helm/streaming/topics.yaml) 每行依次为 Key 语义、Value、Producer 和 Consumer。
部署模板固定三副本、最小 ISR 2、zstd，local/development 保留 7 天，staging/production
候选 30 天。仅 latest-state 使用 compact，原始事实只用 delete。Broker 禁止自动建 Topic。
v1 是 Value 主版本。Stream Schema 单独绑定 Registry。device_order 按 user_id、
device_id、collector_instance_id 排序，直接复用阶段 0 黄金向量实现。
字段必须存在，UTF-8 值逐项加 4 字节大端长度。其他语义遵照规范，缺少具体 Registry
或 Proto 的业务生产者仍待所属工作包冻结，禁止根据角色说明推测线上编码。
测试只向隔离集群发送合成 RawEventRecord 和处理错误通道的合成探针。

| 测试身份 | 允许的 Topic（省略 lc. 与 .v1） | 组 |
| --- | --- | --- |
| lc-ingestion | 写 raw.events、raw.series-metadata、corrections、tombstones、data-quality | 无 |
| lc-flink | 读 raw.events、corrections | lc-flink-v1 |
| lc-flink-output | 写 normalized.events、device.latest-state、sessions.application、sessions.presence、processing.late-events、processing.errors、data-quality | 无 |
| lc-hot-sink | 读 device.latest-state、sessions.application、sessions.presence | lc-hot-v1 |
| lc-lake-sink | 读 raw.events、corrections、normalized.events | lc-lake-v1 |

[授权表](helm/streaming/clients.yaml) 使用精确资源名，分别签发 mTLS 身份。
不向控制 API、Public 或未实现的消费者预发凭据。KafkaUser 源 Secret 由 Strimzi
管理，External Secrets 在目标区用限名读取身份注入只读卷。平台团队负责轮换。
消费者只持有对应证书与 Broker CA。轮换时验证客户端重新加载后再撤回旧授权，
紧急撤销优先删除受影响 principal ACL，再替换身份并验证拒绝。不可仅删除副本 Secret。
与 Registry 不兼容的升级必须按 ADR-004 创建新主版本，双读写并对账后退役旧版本。

执行原生接口时使用已创建的隔离测试集群，命令如下。

```bash
python infrastructure/tests/acl.py --list --stage R1-03
python infrastructure/tests/acl.py --stage R1-03 --adapter infrastructure/tests/streaming/kafka_acl.py
```

保留原有 20 例，增补派生输出 6 例及两个 Sink 交叉读取拒绝。适配器 stdout 仅输出
allow 或 deny，拒绝附带固定异常类作为 stderr 证据。不接受网络故障、认证失败或未知结果。
ISR 测试先确认三副本同步并替换 Leader，核对原始记录。再暂停 Strimzi 调谐，
删除两个 Broker follower，保留三个 Controller。写入前后均要求 Leader 在线且 ISR 为 1。
发送启用幂等和 acks=all。最小接入探针只在取得有效 offset 后返回 200，否则返回 503。
故障验收还要求原生副本不足异常，单纯超时不能通过。恢复 ISR 后重新验证。
这只覆盖最小平台接入路径。正式接入还须持久化逐项终态、处理未知结果和精确重试。

## Flink 状态与回滚

[测试作业](tests/streaming/Recovery.java) 消费确定性有界序列，按单键累加。
并行度 1、最大并行度 16、HashMap 状态后端，每 10 秒一次 EXACTLY_ONCE Checkpoint，
超时 90 秒，故障固定等待 3 秒重启，最多 5 次。各算子 UID 固定，不能忽略未恢复状态。
该测试不覆盖生产 Kafka Source、业务 Watermark 或跨外部 Sink 的全局 exactly-once。

Kubernetes HA 元数据、Checkpoint、Savepoint 分别使用 s3a://lc-state/proof/ 下的
ha、checkpoints、savepoints。隔离 SeaweedFS 使用单独 PVC。cert-manager 签发服务证书，
JVM 校验主机名与信任根，Job 仅获测试桶身份。远端环境须由外部接口提供独立凭据和信任。
[恢复流程](tests/streaming/recovery.py) 验证真实 Checkpoint 位置，删除 TaskManager，
检查从非零状态恢复并核对后续序号与累加和。升级前以 savepoint 模式挂起，
保存持久位置。测试故意使用不存在的入口类，要求看到相应失败后删除失败部署，
重启存储 Pod，从同一 Savepoint 和旧镜像重建并再次核对状态与 Checkpoint。
正式变更前须保留旧镜像、配置与快照，验证状态兼容后再晋级。禁止删除正式 PVC。
本次开发回滚只需清理独占集群并回退到 b73adff。

[监控接口](helm/streaming/observability.yaml) 列出 Broker、Lag、磁盘、Producer、Checkpoint、
反压、水位、重启与状态大小的来源。保留默认拒绝，R1-06 接入时只授权指定采集身份。
