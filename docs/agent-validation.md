# 自主调查 Agent 验证记录

2026-11-21；执行者：AI；Windows / Python 3.10.11 / Streamlit 1.65.0。

- 命令：`.venv\Scripts\python.exe -m unittest discover -s tests -v`。
- 实际结果：50 tests，12.215s，OK，退出码 0。完整输出见 agent-tests.txt。
- 覆盖：动态历史过滤与指定比较、趋势分支、无历史、追问暂停与恢复、未知工具与参数校验、虚构引用、未比较即完成、模型拒绝用工具、调用预算、接口失败保留证据、畸形响应、UI 授权与旧任务失效。
- 启动：`.venv\Scripts\python.exe -m streamlit run streamlit_app.py --server.port 8510 --server.headless true`，本地 HTTP 200，核对后停止。
- 模型调用均使用明确标注的 FakeClient，合成跑步1 km/300秒与1 km/311秒返回 different。真实并行智算云、真实截图、用户本人运行未在本次验证。

与此前固定 analyze_run/compare_confirmed_runs 流程的变化：调查 Agent 根据问题与工具返回结果选择下一项工具与参数，支持多次检索、选择基线、追问暂停和恢复，结束时校验引用证据。尚无模型语义正确性自动证明，报告保留 Python 原始证据供核对。调查状态在当前浏览器会话中，关闭后不会自动恢复；可下载调查报告和记录。
