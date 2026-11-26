# OpenHIS 任务如何交给 DSH

`gui_runner.py` 读取任务库，为 Browser Use 或 Computer Use 生成独立运行材料。适配器支持 39 项单项、8 项中程候选和 2 条分阶段长程任务。

## 先跑登录页

```sh
cd /path/to/OpenHIS-allergy
./openhis.sh status
python3 "HIS任务/正式评测任务/gui_runner.py" smoke --mode bu --run-id SMOKE-BU-01
python3 "HIS任务/正式评测任务/gui_runner.py" smoke --mode cu --run-id SMOKE-CU-01
```

把各自生成的 `dsh-prompt.txt` 分别交给新的 BU 或 CU DSH 会话。运行编号也用于工具轨迹，已有轨迹的编号无法再次启动。两种工具都从独立、未登录的 Chrome 打开 OpenHIS。CU 使用 PTC 模式和能接收图片的模型路由。修改宿主插件后完全退出并重开 DSH，再用登录页冒烟确认加载了新版本。

`openhis_cu_start_log` 返回本轮独立测试进程的 PID。用该 PID 字符串调用 `getApp`，从 `listWindows` 选取 OpenHIS 窗口。截图固定窗口，鼠标沿用此窗口 ID。macOS 键盘用隔离测试进程的 `appHandle`，宿主要求进程只有一个可见业务窗口并关联到该窗口的截图。宿主在派发前拦截 `getState`、可访问性元素操作、其他 Chrome 进程和其他业务工具。`openhis_cu_end_log` 同时关闭本轮窗口。BU 的定位失败会给出缺少控件、匹配重复、等待超时或窗口不可用等原因。 [首轮 BU 与 CU 固定病例记录](../../试跑记录/历次报告/20261126-G03-01-接诊与历史回顾-首轮双模式.md) · [首次严格 CU 重跑](../../试跑记录/历次报告/20261126-G03-01-接诊与历史回顾-首次严格CU.md)

## 生成业务题面

```sh
python3 "HIS任务/正式评测任务/gui_runner.py" list
python3 "HIS任务/正式评测任务/gui_runner.py" template G03-01 > /tmp/openhis-G03-01-bu.json
```

评测员为两种模式分别预置业务等价的虚拟实例。将已核对的病例或单据编号填入 `case_inputs`，把各岗位的科室和工作范围填入 `role_context`。在 `preflight.evidence` 填写实际核对结果或证据位置。处于暂缓清单的任务还需在 `gap_resolution` 记录原问题已经如何核实解决。前置检查以实际页面和权限为准。登录凭据通过现有登录环节提供。

```sh
python3 "HIS任务/正式评测任务/gui_runner.py" prepare G03-01 \
  --mode bu --instance /tmp/openhis-G03-01-bu.json --run-id G03-01-BU-01
```

默认材料和轨迹集中在 `HIS任务/试跑记录/<运行编号>/`。`instance.json` 保存发题时的具体实例。模型收到 `dsh-prompt.txt`，其中有题面、当阶段材料、岗位范围及工具启动与结束指令。评测员使用 `assessor.json` 中的详细依赖、验收点及预检证据。 [试跑目录](../../试跑记录/README.md)

## 多阶段任务

用 `list` 查询阶段编号，在 `template` 和 `prepare` 命令中加 `--stage`。例如 L01 的初诊阶段是 `initial_visit`，复诊阶段是 `followup`。后续阶段填写前阶段运行号、已核验的交接证据和实际业务编号。适配器检查上游材料是否对应同一任务、实例、渠道和正确的前序阶段，只将本阶段所需材料放入题面。每阶段使用新的运行编号。

## 复算动作和耗时

发题时记录一条带时区的 ISO 8601 时间。运行后，评测员从原轨迹选定最后一次确实核对目标结果的观察序号，并独立回查原生业务状态。

```sh
python3 "HIS任务/正式评测任务/gui_runner.py" metrics "$trace_path" \
  --mode bu --run-id G03-01-BU-01 \
  --issued-at "$issued_at" --final-readback "$readback_sequence"
```

`trace_path` 指向 `HIS任务/试跑记录/<运行编号>/轨迹/{du,cu}/<会话编号>/trace.jsonl`。提前停止可用 `--stopped-at` 传入实际停止时刻。程序核对运行编号、模式、会话和连续序号，核验最后回读文件的 SHA-256，分别输出已发出的动作、观察、工具失败和无法确认已发出的动作。通过的运行要求轨迹正常结束，且选定回读晚于实际界面动作。严格 CU 还核查整轮非视觉调用、前置截图与动作的窗口对应关系。业务是否完成由评测员依据 `assessor.json` 和 HIS 回查判定。

目前由评测员在 DSH 客户端发出生成的题面。病例预置、岗位权限和实际模型路线按每次试跑核对。 [试跑就绪检查](GUI试跑就绪检查.md) · [评测执行与计量](评测执行与计量.md)
