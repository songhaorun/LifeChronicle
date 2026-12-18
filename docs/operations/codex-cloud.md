# Codex Cloud 开发环境

环境只关联 songhaorun/LifeChronicle。使用独立 Linux x86_64 工作区，保留 Windows CI。基础镜像需要 Bash、Python 3.11+、Git、curl、tar、xz、unzip、sha256sum、C 编译器和标准 Linux 构建工具。无需个人凭据。

## 安装与验收

安装脚本从仓库根目录执行，安装工具到忽略目录 `.tools/linux`，不改系统默认工具。下载包按 SHA-256 校验，语言依赖由各自的锁文件与包管理器解析。首次编译也需要访问依赖源。

```bash
bash scripts/bootstrap-cloud.sh
```

在已配置的 LifeChronicle 云环境中，安装器会创建 `.tools/activate-cloud.sh`。
它使用当前任务提供的 HTTPS 代理与系统 Java 信任库访问 Maven，避免 Gradle 直接解析外网域名。
普通 Linux 开发机使用仓库脚本。新 shell 中执行以下命令并核对当前提交、环境、十个步骤和退出状态。

```bash
set -e
if [[ -f .tools/activate-cloud.sh ]]; then
    source .tools/activate-cloud.sh
else
    source scripts/cloud-tools.sh
fi
python scripts/phase0_gate.py --report .tools/phase0-cloud.json
git diff --check
git diff --exit-code -- generated
git status --short
```

上述命令将报告写入 `.tools/phase0-cloud.json`。不要将本机或云端临时报告覆盖到历史验收记录。更新工具版本时同步更新安装器的校验值并重建环境。

## Docker 与 kind

2026-12-19 的 Codex Cloud 配置会话中，rootless Docker 29.9.2 成功运行 hello-world。
kind 0.30.0 在创建节点前要求 systemd 的 `Delegate=yes`，用户会话总线不可用。
该环境尚不能用于 kind 集群验收。运行时变更后可重新探测。

仅在一次性开发工作区、本机 Unix socket 上运行。单独安装探测工具，避免下载故障阻断阶段 0。

```bash
bash scripts/bootstrap-cloud.sh --kind
bash scripts/cloud-smoke.sh
```

脚本检查 Docker 服务端、运行一次性容器、用独立 kubeconfig 和随机名称建群，验证节点 Ready 和 API readyz 后删除该集群。若进程被强制终止，只检查日志中本次创建的集群名。不要连接外部 Docker、调整宿主权限或删除既有集群。镜像拉取、嵌套容器、节点启动及清理故障应分别记录。这些检查不覆盖 INF-C001 至 INF-C017。
