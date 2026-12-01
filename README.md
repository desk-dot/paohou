# 跑后 · 个人跑步复盘工作台

跑后面向使用 Keep 记录跑步的个人跑者：记录每次跑步、比较同类历史、回看阶段变化，并让 Agent 围绕具体问题查证据、追问和交付下次观察任务。

## 快速开始（Windows）

1. 完整解压程序包；需要 Python 3.10 或更新版本。
2. 双击 `start-paohou.cmd`。首次联网创建 `.venv` 并安装 `requirements.txt`，以后直接启动。
3. 按命令窗口显示的地址打开页面，通常为 `http://127.0.0.1:8501`。
4. 选择“手动录入”或导入 JSON，填写日期与训练背景，核对并确认。
5. 点击“生成本地复盘”：**跑步与报告自动保存**。关闭页面后，到“跑步档案”“报告中心”查看。

本机日志、统计、目标、CSV导入和离线复盘不需要API Key。截图识别与AI调查需要模型服务。

## 工作台功能

| 页面 | 可以完成的事情 |
| --- | --- |
| 本次复盘 | 截图/手动/JSON输入、人工确认、校验计算、保存、离线和AI复盘、历史比较、自主调查 |
| 训练总览 | 日期和训练目的筛选、周/月跑量、每日明细、等长周期比较、完整度、路线分组、阶段报告归档 |
| 跑步档案 | 搜索、补记背景、载入修改数值、删除、单次JSON导出 |
| 报告中心 | 按标题/日期/类型搜索，查看生成时快照和证据，下载或删除 |
| 调查任务 | 关闭后恢复、回答追问、查看失败证据、取消或删除、接受观察建议 |
| 目标与观察 | 自定周期目标、进度计算、调整与归档、观察清单和完成反馈 |
| 导入与备份 | CSV预览与整批校验、全程CSV导出、整个工作台备份和合并恢复 |

所有示例都是人工合成数据。体验长期流程：在“导入与备份”选择 `examples/workspace-demo.csv`，核对后确认导入；训练总览日期选择 2026-10-01 至 2026-11-30。该示例含24次合成跑步。不会自动混入你的日志。

## Agent 做什么

在本次复盘的第5区输入具体问题，例如：

- “这次配速与近期同类记录相比差多少？需要补记什么？”
- “近28天记录的跑量变化怎样，我设的目标完成多少？”
- “这次前后半程有什么差异，上次观察任务是否有反馈？”

确认数据、配置模型并授权发送调查所需信息后，Agent 自主选择12项只读工具：本次分析、历史检索、历史比较、近期趋势、周期统计、完整度、分段分析、同类分布、目标进度、观察反馈、追问和完成。

它会根据工具结果继续选择步骤，必要时暂停等你回答。调查在每轮和安全检查点自动保存，在“调查任务”可跨会话继续；API失败和预算耗尽也保留已获得证据。报告成功后自动进入报告中心。你可以主动把报告中的下次观察任务加入清单，后续填写实际结果，再供下次调查使用。

每项调查最多10轮请求、18次工具调用、2次追问。工具不执行任意代码或改动数据库；目标和观察清单由你操作保存。完成时检查引用证据是否存在，**不等于自动证明模型每句话都正确**。原始工具数据随报告保留供核对。

## 保存与隐私

- 默认数据库：`%LOCALAPPDATA%\Paohou\runs.sqlite3`。可用 `PAOHOU_DATA_DIR` 指定其他目录。
- 生成复盘或开始调查时自动保存确认记录；仅编辑输入不会自动写入。也可单独点击保存按钮。
- 同一天且校验后数值相同的记录复用；修改已载入的记录会更新该条，旧报告仍保留当时快照。
- 模型请求失败时，已确认跑步和已保存的调查进度仍保留；没有成功报告不会伪造成功报告。
- API Key 只在当前会话/环境变量中，数据库和导出不保存密钥或模型隐式推理。
- AI调用会发送相应确认数据、背景和检索摘要。整个本机数据库不会被自动上传。
- 删除跑步不删除旧报告/调查快照；需要清理时请分别在对应页面删除。
- 工作台备份包括跑步、报告、调查、目标和观察清单，含个人数据；请保存到你自己的位置。
- 恢复前整批校验，然后事务合并，保留现有内容。相同编号的任务、目标和观察不覆盖。
- CSV只保存全程汇总字段；分段和全部内容迁移请用工作台JSON备份。旧 `paohou-history-v1` 仍可在本次复盘的日志区导入。

## 模型配置

在侧栏填写 API Base URL、API Key、截图模型与复盘模型。截图模型需支持图片输入，复盘模型需支持 Chat Completions 工具调用。

并行智算云：`https://llmapi.paratera.com/v1`。模型 ID 使用账号可用列表中的真实名称；不要追加 `/chat/completions`，程序会拼接。也可使用其他兼容HTTPS服务。

环境变量：`RUN_BASE_URL`、`RUN_API_KEY`、`RUN_VISION_MODEL`、`RUN_REVIEW_MODEL`。程序不会自动读取 `.env` 或 OpenCode 配置。

本轮未使用用户密钥调用真实接口。FakeClient 测试不能证明某个真实模型服务兼容或回答准确。

## 统计规则

全程与部分分段不混算；缺失值不猜测；爬升不等于海拔。阶段跑量与目标进度只计全程记录，汇总均配速按总用时÷总距离计算。

历史比较要求同统计口径，距离差不超过较短距离10%；训练目的与路线可以进一步筛选。同类配速分布至少需要3条。分段统计按段长加权。

工程容差、记录量变化和配速差只描述记录，不证明体能提升、疲劳或伤病原因。目标由用户设定，程序不会为赶目标推荐补跑或加量。未录入也不等于没有跑步。

## 命令行（完全离线，仅Python标准库）

单次复盘入口保持兼容：

```powershell
python review_file.py examples/demo.json
python review_file.py examples/demo.json --output review.md
```

工作台管理：

```powershell
# 查看现有本机记录和统计
python workspace_cli.py list
python workspace_cli.py summary --start 2026-11-01 --end 2026-11-30

# 先预览，确认后才写入
python workspace_cli.py import-csv examples/workspace-demo.csv
python workspace_cli.py import-csv examples/workspace-demo.csv --commit

# 备份不覆盖已有文件；恢复默认只预览
python workspace_cli.py backup paohou-backup.json
python workspace_cli.py restore paohou-backup.json
python workspace_cli.py restore paohou-backup.json --commit

# 指定独立测试库，不接触个人日志
python workspace_cli.py --db demo.sqlite3 summary
python workspace_cli.py report --end 2026-11-30 --days 28 --output period-review.md
```

## 开发与验收

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
python tools/code_size.py
```

代码统计分别报告功能、测试、工具的物理行数及去除空行/注释/docstring后的行数；不把依赖、文档、数据或运行日志算作功能代码。

设计、模块划分与本轮边界见 `docs/workspace-design.md`；规则见 `AGENTS.md`；历史设计和阶段调整见 `PLAN.md`。`docs/opencode-first-task.md` 是练习计划，不是实际会话记录。

代码由 AI 辅助开发；自动测试和本人实测分别留证。真实截图识别质量、真实模型效果、学生本人操作记录仍需单独验收。
