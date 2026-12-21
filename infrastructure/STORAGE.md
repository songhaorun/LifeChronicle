# R1-04 存储实施记录（验收中）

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
