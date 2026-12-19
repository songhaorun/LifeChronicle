# LifeChronicle 开发指南

- 从 [工程契约](docs/contract/project-contract.md)、[总体架构](docs/architecture/overall-architecture.md) 和 [任务清单](docs/planning/tasks/README.md) 确认工作包与依赖。阶段 1 进度以[基础任务清单](docs/planning/tasks/foundation-and-contracts.md)为准。
- 云端开发前核对远程分支和当前提交，保留已有修改。按[基础设施说明](infrastructure/README.md)执行静态验证，真实 kind 集群验收放在 GitHub Actions，检查运行对应的提交和清理结果。
- 遵循 [贡献流程](CONTRIBUTING.md)。协议以 [事件规范](docs/protocol/event-stream-spec.md) 为准。变更架构先更新 ADR，保持原始事实不可变和私有数据隔离。
- 只使用合成测试数据。不得提交凭据、下载缓存、真实采集数据或未脱敏日志。不得手改 generated 下的生成产物或跳过失败检查。
- 已配置的 Codex Cloud 每个新 shell 先执行 `source .tools/activate-cloud.sh`。普通 Linux x86_64 首次运行 `bash scripts/bootstrap-cloud.sh`，每次执行 `source scripts/cloud-tools.sh`。Windows 使用现有 PowerShell 工具链。
- 在仓库根目录运行 `python scripts/phase0_gate.py --report .tools/phase0-cloud.json` 和 `git diff --exit-code -- generated`，保留已跟踪的历史报告。
- 阶段 0 涉及 Go、Rust、Java、Kotlin、TypeScript。版本见 [工具锁](toolchain.lock.json)。云端容器探测见 [环境说明](docs/operations/codex-cloud.md)，与正式基础设施验收分开。
- 使用独立分支并按 [提交规范](docs/governance/commit-convention.md) 记录工作包、验证和兼容影响。所有验收条件满足后再勾选工作包。报告实际环境、失败项和未执行项。
