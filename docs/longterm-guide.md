# 长期流程使用说明

## 先体验，再放入自己的记录

完整解压后双击 `start-demo.cmd`。首次安装依赖，在独立的 `%LOCALAPPDATA%\PaohouDemo-v3` 创建人工合成演示。无需模型或截图即可体验本地流程。重开演示保留修改；若需全新演示，可用 `python demo_workspace.py --db 新路径.sqlite3`，已有文件不会覆盖。

正式使用双击 `start-paohou.cmd`。两种入口默认使用8501端口，切换前关闭原服务。正式数据库仍为 `%LOCALAPPDATA%\Paohou\runs.sqlite3`，老数据增量升级。侧栏下拉框切换页面；填写表单后需点击保存，仅编辑未提交的表单不会持久化。

## 每周安排与执行

“计划与日历”创建有起止日期的计划，填写自己的目的。添加单次安排，或选择星期、每次距离/分钟，预览后重复创建；系统不自动增加跑量，同名同日安排跳过已有项。

改期时选择日期区间与移动天数，核对原日期/新日期后确认。只移动待执行安排；超出所属计划日期会拒绝，可先扩展周期。完成、跳过、取消的安排保留原日期与说明。

跑完先保存确认数据，再到“执行核对”，从前后七天候选日志中选出真正对应的记录并确认。日期接近只是候选，不会自动关联。同一跑步不能重复计入多个安排。没有日志也可填写明确的执行说明，数值统计仍保持未知。完成率以到期安排为分母，未来安排不会提前扣分。

日历同时列出安排和已记录跑步；ICS可导入常用日历软件，为全天事项，不含定位或自动提醒。

## 导入与核对

“导入待核对”支持CSV、JSON和GPX。CSV指定日期、距离、用时对应列，并明确选择米/公里、秒/分钟/时分秒、厘米/米。支持UTF-8和GB18030，每批最多1000条。

“加入待核对区”只保存草稿。坏数字可保留待修订，不能进入正式日志。关闭页面后仍可继续修改日期、数值、背景和说明。确认所选记录后才入库；任一项无效或版本冲突，整批不写入。重复项复用已有日志，不覆盖背景。无需入库的项可注明原因后忽略，处理流水可导出。

JSON每条最多1 MiB、文件最多5 MiB，多文件最多20个且合计20 MiB。日期缺失需自己填写，不替换为今天。完整工作台备份不能当作单次JSON。

GPX仅支持实际记录的 `trk/trkseg/trkpt`，不把规划路线 `rte` 当作实际跑步。日期按所选UTC偏移转换；缺时间时用时留空。多段不连接直线，采样间隔不推断为休息或运动。单段且时间连续时可选择插值分段；人工用时不能混用原插值分段。坐标和原文件不持久化。

## 整理与装备

按日期、距离、目的、路线、标签、收藏和口径组合筛选。保存为收藏集后，未来匹配的新记录自动进入结果。CSV仅导出全程；完整迁移用JSON备份。

可编辑标签、场地、装备、备注，批量补记默认只填缺项。先预览前后值，再确认；操作前保存检查点，逐条记录版本。重复候选按同日期同校验数值查找，本人确认才合并：保留所选背景，其他记录进入回收站，计划关联指向保留记录。相近数字只显示线索，不自动合并。

装备公里数只计明确关联的全程，加上自填的录入前公里数。检查间隔由本人设置，只提示检查，不判断寿命。部分分段单独计数；购入/停用日期外的关联提示核对。

## 观察与复盘

每日记录可填睡眠、精力、时间和背景，空白保持未知；按日期对照不是健康诊断或因果证据。

长期观察先写问题，选择不重叠的基线/观察期、指标、距离/路线/目的/标签、最少样本数和记录方法。样本不足不算差值；结果带样本编号、缺项和构成差异。结束观察保存本人总结，计算仍反映当前日志；需固定证据请下载当次计算快照。

周复盘将事实、计划执行、缺项与本人反思放在一起。草稿可跨会话继续；定稿需写下期观察重点，之后不可覆盖。修改旧日志不重写定稿。新调查可读取此前定稿重点以核对跟进，是否执行仍由本人决定。

## 备份与迁移

“备份与恢复”点击准备后下载当时快照，包含长期流程、报告、调查、待核对区、回收站和版本历史。恢复先在临时库校验再事务合并，同编号冲突保留本机，不能当作整库回滚。恢复某次旧数值用“数据整理 → 修改历史”；找回删除记录用回收站。

检查点在数据库旁的 `backups`，校验文件哈希和引用关系；文件移动或修改会提示。没有后台定时备份或自动清理。检查点凭据属于本机，不随完整备份迁移。

旧 `paohou-workspace-v1` 使用“导入与备份”，只含原工作台；新版 `paohou-longterm-v1` 使用新版恢复页，格式不能混用。

## 离线CLI

在程序目录运行，可将 `python` 换成 `.\.venv\Scripts\python.exe`。无需Streamlit/API Key。修改需 `--commit`，输出文件不覆盖已有内容；路径有空格加引号。

```powershell
python longterm_cli.py --db trial.sqlite3 import examples/workspace-demo.csv --format csv
python longterm_cli.py --db trial.sqlite3 import examples/workspace-demo.csv --format csv --commit
python longterm_cli.py --db trial.sqlite3 inbox
# 将“批次ID”替换为真实输出
python longterm_cli.py --db trial.sqlite3 inbox --batch 批次ID
python longterm_cli.py --db trial.sqlite3 inbox --batch 批次ID --commit
python longterm_cli.py --db trial.sqlite3 search
python longterm_cli.py --db trial.sqlite3 annual 2026 --output annual.json
python longterm_cli.py --db trial.sqlite3 review --start 2026-11-01 --end 2026-11-07 --next-focus "下次补记天气" --finalize --commit --output week.md
python longterm_cli.py --db trial.sqlite3 backup complete-backup.json
python longterm_cli.py --db second.sqlite3 restore complete-backup.json
python longterm_cli.py --db second.sqlite3 restore complete-backup.json --commit
python longterm_cli.py --db second.sqlite3 health
```

`save` 从JSON创建或修订计划/装备/日记，修订需 `--id` 和真实 `--revision`。`schedule/shift/match/complete` 管理执行，`tags/bulk` 补记，`history/revert/recycle` 恢复；子命令加 `--help` 查看参数。预览可能初始化表和旧记录稳定编号，但不会导入或修改活动数值。
