# 长期使用工作台验证记录

日期：2026-12-01。执行者：AI。Windows，Python 3.10，Streamlit 1.65.0。

## 自动测试

命令：`.venv\Scripts\python.exe -m unittest discover -s tests -v`

实际结果：80 tests，63.683s，OK，退出码0。完整输出见 `workspace-tests.txt`。

覆盖新增旧库兼容、自动保存与重复生成、报告快照保留、调查关闭后恢复、任务版本冲突、目标与观察反馈、周期边界和统计口径、CSV预览和整批拒绝、备份恢复幂等、命令行进程与不覆盖已有文件，以及六个长期工作台页面的实际Streamlit交互。

## 启动和程序包

以独立测试数据目录启动 `streamlit run streamlit_app.py --server.port 8512 --server.headless true`，服务启动成功；`Invoke-WebRequest http://127.0.0.1:8512` 返回200，完成后停止服务。

从候选运行包解压到临时目录，使用系统Python运行新CLI：导入 `examples/workspace-demo.csv` 成功，得到24条全程记录、126.0km合计；导出工作台备份、重复恢复成功且没有新增重复记录。旧 `review_file.py examples/demo.json` 退出码0。压缩包CRC核对通过；没有包含虚拟环境、Git目录、数据库或权重。

浏览器预览工具启动时报告目录无效，未完成独立浏览器视觉检查；页面行为已由Streamlit AppTest覆盖。真实并行智算云、真实图片及学生本人实测未在本轮执行。所有模型测试均为FakeClient模拟。

## 代码量口径

执行 `python tools/code_size.py`，完整逐文件统计见 `workspace-code-size.json`。

- 功能代码：16个Python文件，2730物理行；排除空行、注释、docstring后2421行。
- 测试代码：9个Python文件，991物理行；同口径847行。
- 统计工具：1个Python文件，48物理行；同口径41行。
- Python合计3769物理行，同口径3309行。另有Windows启动脚本。

SQL与实际提示词字符串是运行时常量，计入代码；依赖、文档、样例、日志不计。不是9000行，也不把测试和文档算成功能代码。项目范围按可使用的工作流验收。
