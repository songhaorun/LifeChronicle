# R1-04 存储实施记录

## 选型与供应链边界

[MinIO 上游](https://github.com/minio/minio) 已归档且明确停止维护。
[最后发布](https://github.com/minio/minio/releases/tag/RELEASE.2025-10-15T17-29-55Z)
修复 GHSA-jjjj-jwhf-8rgr，GitHub Release 未提供二进制附件。
不依赖旧 Docker Hub 镜像。按部署规范 §6.5 保留 local MinIO，
仅在隔离集群从校验过的源码构建，禁用公网入口，不分发该镜像。
AGPL-3.0 源码提供义务和未修补漏洞风险必须在任何分发或联网部署前复核。
生产候选为托管 S3，须验证版本、KMS、条件写入、跨区复制与审计。
AIStor 需要另审许可，SeaweedFS 4.58 仍限 R1-03 夹具。
更换 local 实现须先提交 ADR，经维护者接受后同步规范和兼容测试。

[CloudNativePG](https://cloudnative-pg.io/docs/1.30/) 管理 PostgreSQL 17，
[Altinity Operator](https://github.com/Altinity/clickhouse-operator/releases/tag/release-0.28.0)
管理 ClickHouse 25.8。保留原数据格式主版本。
[Polaris](https://polaris.apache.org/) 可提供 REST 授权及凭据下发，
但引入额外服务、引导凭据和持久库。合成验证优先采用
[PyIceberg SQL Catalog](https://py.iceberg.apache.org/configuration/#sql-catalog)
和独立 PostgreSQL 权限域，表指针事务与对象版本分开验证。
Iceberg 使用 format v2。Kafka offset 只作为合成归档血缘，
不预写入事件契约。Flink 2.2.2 状态使用自身 S3 插件，
不将 Python 客户端的测试外推为 Flink Iceberg Connector 兼容性证据。

## 部署入口及验证范围

[独立 Actions](../.github/workflows/r1-04.yml) 每个 Job 都按 PR head SHA 签出，
在 Ubuntu Runner 上新建专属 kind，复用 R1-01 的 Core、Pod Security、CNI 和身份准入。
hot 作业部署 Altinity 和 Keeper，lake 作业依次部署 MinIO、CloudNativePG、
SQL Catalog 和 R1-03 的 Flink 验证 Job。失败后只报告异常类别、对象状态和固定分类，
最终销毁该集群。不得将这个入口连到持久环境。

| 组件 | 选型和边界 | 主要持久状态 |
| --- | --- | --- |
| PG | CloudNativePG 1.30.3，PostgreSQL 17.10，PgBouncer 1.25.1 | ledger 与 catalog 各自的 PVC、基础备份和 WAL |
| 私有热库 | Altinity 0.28.0，ClickHouse 25.8，Keeper 使用同一镜像 | 各副本数据 PVC，Keeper 日志和快照 PVC |
| S3 | MinIO RELEASE.2025-10-15T17-29-55Z，mc RELEASE.2025-08-13T08-35-41Z | 隔离验证使用单节点 4 GiB PVC，非生产容量建议 |
| Catalog | PyIceberg 0.12.0 SQL Catalog，Arrow 26.0.1 | catalog 库中的命名空间和事务表指针，S3 中的 metadata、manifest 和 Parquet |

上游版本及镜像摘要见 [versions.yaml](versions.yaml)。Operator 使用已校验的整包
manifest（含 CRD），不是另行下载未锁定的 Chart。Python 依赖按
[哈希锁](tests/storage/requirements.txt) 安装。仓库自有 Chart 和合成测试代码由 Git SHA
标识。测试镜像只加载到专属节点，Never 拉取。生产禁止直接使用这个镜像。
CloudNativePG 的原生 Barman 集成已弃用，升级到 1.32 前须迁移到
[插件](https://cloudnative-pg.io/plugin-barman-cloud/) 并复做两库和 Catalog 恢复。

在仓库根目录加载工具环境，PATH 中包含锁定的 Helm 后运行以下检查。

```bash
python infrastructure/tests/check.py
python infrastructure/tests/test_security.py
python infrastructure/tests/storage/check.py
python infrastructure/tests/acl.py --list --stage R1-04
```

离线客户端测试另用 Python 3.12 隔离环境安装 requirements.txt（--require-hashes），
运行 `python infrastructure/tests/storage/test_lake.py`。临时 SQLite 仅检查客户端 API，
不计入服务端验收。真实 ACL 在专属集群中按 endpoint 分批运行同一个 acl.py。
拒绝证据为 PostgreSQL 42501 或明确的数据库 CONNECT 拒绝、ClickHouse 497
与 ACCESS_DENIED、S3 AccessDenied。拒绝用例前先创建目标资源。TCP 阻断单独计数。

## 凭据和持久化

| 工作负载 | 数据库边界 | 对象权限 |
| --- | --- | --- |
| lc-control-api | control-pool → control，control_api 对 state 合成表可查、插入和更新 | 无 |
| lc-ingestion | ack-pool → ack，ingestion 对 state 合成表可查、插入和更新 | 仅 PutObject 到 bronze/series/raw/ |
| lc-hot-sink | lc_hot_sink 仅 INSERT private_hot.events | 无 |
| lc-query | lc_query 仅 SELECT private_hot.events | 无 |
| lc-lake-sink | writer 可创建 bronze 命名空间和 events 指针、推进指针 | bronze/warehouse/events/ 读和写 |
| lc-cold-query | reader 仅读 bronze 表和命名空间 | bronze/warehouse/events/ 仅读 |
| Flink proof | 无 | state 仅管理 flink-state/proof/ 状态文件，独占桶列表 |
| PG WAL 和基础备份 | 各集群独立 archive 和 restore 身份 | backup-ledger 或 backup-catalog 的 postgres/，归档读写，恢复只读，各自可列桶 |
| Public API、OPA | 无 | 无 |

control_owner 与 ack_owner 是非登录迁移角色。业务 Pod 不挂载管理员令牌。
合成验证在运行时生成独立随机口令，按 ServiceAccount 只读挂载同名 -storage 卷。
Catalog 采用原生 PostgreSQL 协议，单独允许两个工作负载到 catalog 实例 TCP 5432，
无 REST 服务。矩阵内 8181 仍为保留端点，不能把 TCP 夹具当作 SQL 授权证据。
PG 客户端校验证书链和主机名。生产发布前须独立接入外部 SecretStore、受管 CA、
KMS、凭据轮换和审计留存。禁止复用临时自签证书、临时密钥或导出根凭据。

silver、gold、temporal-export 和 backup 暂不授予业务访问。所有桶启用版本和 AES256，
仅 _scratch/ 下的临时对象有七天过期规则。Bronze 写入者没有删除、删版本或列桶权限。
版本化可保留同名写入的旧版本，不能代替防覆盖条件或合规保留锁。
永久归档必须使用唯一对象键、固定版本及哈希核对，禁止把覆盖同名对象当作纠正事实。
恢复先冻结写入和生命周期变更，固定 Catalog 恢复时间、表指针及引用文件的版本清单，
按快照读取并校验后再切换。演练在写入静止时把版本和 SHA-256 清单及文件副本保存到 backup/catalog/，
在 backup/restore/ 还原并逐件核对。随后用恢复库的指针从 Bronze 回读历史快照。
桶在同一实例，不模拟整个站点丢失。

## 运维和回滚

- [四环境配置](environments/) 的 local 和 development 单实例，staging 与 production
  使用三实例 PG、三个 Keeper 和两分片双副本热库。热库强制跨节点调度，双分片双副本需四个节点。生产需加密存储类
  和多故障域。资源值是起点，按实际吞吐、WAL 增量、保留天数、压缩率和合并余量复核。
- [迁移目录](tests/storage/migrations/) 仅在空库的显式部署步骤执行。先 expand，
  后按主键分段回填和核对，最后单独评审 contract。002 演练填充 generation 并在非空校验后收紧约束。
  审计触发器仅记录时间、会话角色、操作和关系名。不得在应用启动时执行迁移或重跑建库语句。
- 单实例演练使用即时检查点，多副本保留平滑检查点。每天 02:00 调度基础备份，WAL 持续归档。季度演练前检查最近备份和归档延迟。
  使用新的恢复 Namespace，严禁复用源 PVC。按恢复点核对源库和目标库后再决定切流。
  监测 pg_stat_archiver、复制延迟、池等待、磁盘余量、备份年龄及失败次数。
- ClickHouse 按月分区，业务键为 stream、day、event，revision 决定最新版本，
  热数据 TTL 为 30 天。监测 system.merges、system.replicas、system.replication_queue、
  system.disks、system.events 和 system.errors。使用独立的延迟直方图，不采集查询正文。
  [重建输入](tests/storage/rebuild.py)固定 snapshot ID、文件和 offset 范围，写入新热表，核对后切读指针。
  实际业务回放留给后续阶段，禁止接入 Public Snapshot。
- 监测桶版本增长、未完成分片、PVC 水位、元数据提交失败和文件校验失败。
  回滚先暂停写入和归档消费者，保存还原点及 Flink Savepoint，恢复兼容版本的
  Chart、策略与镜像，重跑拒绝测试和快照回读。不得通过删除 PVC、降级数据格式、
  清空 Bucket 或覆盖 Bronze 来回滚。控制器降级前独立验证 CRD 和存储版本兼容性。
