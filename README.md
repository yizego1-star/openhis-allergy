# OpenHIS 过敏科研究工作台

基于 OpenHIS 2.0.8 改造的过敏反应科工作台，用于研究环境中的专科门诊流程模拟、历史病例复核和智能体评测。

- **专科流程** · 在原生 HIS 中完成挂号、接诊、诊断和病历等操作，增加专科工作台、历史时间线、检查结果和脱敏治疗记录视图。
- **病例复核** · 将 OCR 材料结构化为待审候选，保留原件定位和版本，经人工核对后发布供历史回顾。
- **模拟与评测** · 支持 MCP 与 GUI 两类评测路径，覆盖跨岗位协作、模拟检验和任务执行记录。

## 项目结构

| 目录 | 内容 |
| --- | --- |
| [openhis-itai-pro/](openhis-itai-pro/) | OpenHIS Java/Spring 后端、Vue 前端及过敏科改动 |
| [allergy-case-workspace/](allergy-case-workspace/) | 专科接口、病例审核服务、OCR 工具、MCP 适配和 GUI 宿主工具 |
| [HIS任务/正式评测任务/](HIS任务/正式评测任务/) | 通用评测流程、任务模板、运行和验收代码 |

## 本地开发

使用 JDK 17、Maven、PostgreSQL 16、Node.js 和 pnpm。构建说明见 [后端](openhis-itai-pro/openhis-health-opensource/README.md)及[前端](openhis-itai-pro/openhis-pro-ui/README.md)。在独立的空白开发库中使用仓库迁移。复制 `.env.example` 为 `.env.local`，填写本地数据库和 JWT 配置。初始化管理员时提供自己的密码，完成后关闭初始化选项。macOS 可通过 `zsh openhis.sh start` 启动已构建的服务。

以 Python 3 运行适配器的隔离测试和握手检查：

```sh
PYTHONPATH=allergy-case-workspace python3 -m his_agent.check
```

评测时用虚构资料为任务模板填充实例。病例和 OCR 原件、数据库及备份、运行轨迹、试跑材料、院点配置和凭据存放在各自的本地环境。

## 上游与许可证

基线为 [OpenHIS 2.0.8，b5cf734b](https://github.com/tntlinking-opensource/openhis-itai-pro/commit/b5cf734b72b628964986081f682f7f32e780f1eb)。上游许可证及声明随 [源码总目录](openhis-itai-pro/LICENSE)、[后端](openhis-itai-pro/openhis-health-opensource/LICENSE)和[前端](openhis-itai-pro/openhis-pro-ui/LICENSE)保留。
