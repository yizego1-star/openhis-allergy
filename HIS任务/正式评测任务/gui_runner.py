"""Prepare DSH GUI runs from the OpenHIS task bank and read their traces."""

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys


BANK = Path(__file__).resolve().parent / "GUI任务集"
RUNS = BANK.parents[1] / "试跑记录"
LEGACY_RUNS = BANK.parents[2] / ".openhis-runtime" / "gui-runs"
LEGACY_TRACES = BANK.parents[2] / "GUI"
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
SECRET_KEY = re.compile(
    r"password|passwd|secret|api[_-]?key|access[_-]?token|credential|cookie|密码|密钥",
    re.IGNORECASE,
)
CU_VISUAL_POLICIES = {"openhis-cu-visual-v1", "openhis-cu-visual-v2"}
CU_WINDOW_ACTIONS = {"click", "typeText", "paste", "pressKey", "sendKeyEvent", "scroll", "drag", "mouseMove"}
MODES = {
    "bu": {
        "trace_mode": "du",
        "name": "Browser Use",
        "start": "openhis_browser_open",
        "end": "openhis_browser_close",
        "method": "使用 openhis_browser_* 观察当前网页并通过可见控件操作。浏览器从独立未登录的窗口开始。定位缺失、重复或页面状态未更新时，先重新观察。",
        "readback": "observe",
        "actions": {"open", "click", "click_text", "double_click_text", "fill", "fill_label", "press", "reload", "scroll", "navigate"},
    },
    "cu": {
        "trace_mode": "cu",
        "name": "Computer Use",
        "start": "openhis_cu_start_log",
        "end": "openhis_cu_end_log",
        "method": "开启纯视觉日志会启动独立的 Chrome 测试窗口。以工具返回的 PID 字符串调用原生 cua getApp，再用 listWindows 定位 OpenHIS 窗口。先对 windowId 截图，鼠标用同一 windowId 和截图坐标。macOS 键盘经该测试进程的 appHandle 发送，省略 windowId。getState 和可访问性元素操作由宿主拒绝。窗口尚未出现时可再次列举；重新选择同一 PID 仍失败时结束日志并报告阻塞。",
        "readback": "screenshot",
        "actions": CU_WINDOW_ACTIONS | {"doubleClick", "navigate", "reload"},
    },
}
SMOKE = {
    "task_id": "GUI-SMOKE",
    "title": "登录页只读冒烟",
    "roles": ["未登录访客"],
    "case_inputs": [{"key": "entry", "description": "OpenHIS 登录页入口"}],
    "initial_state": "浏览器登录页可访问，使用未登录的窗口。",
    "task_prompt": "请在 OpenHIS 登录页找到用户名输入框，使其获得焦点并回读。停在登录页，保持表单空白。报告界面是否可观察和焦点是否可以确认。",
    "workflow": [{"roles": ["未登录访客"], "action": "观察登录页并操作用户名输入框焦点，再回读界面。"}],
    "verification": {"checks": ["登录页可观察", "操作由指定 GUI 渠道发出", "后续观察可以确认焦点", "无业务写入"]},
}


def unique_object(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"JSON 含重复字段 {key}")
        data[key] = value
    return data


def parse_json(text):
    def reject_constant(value):
        raise ValueError(f"JSON 含非有限数值 {value}")

    return json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)


def load(path):
    return parse_json(path.read_text(encoding="utf-8"))


def dump(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def check_id(value, label):
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise ValueError(f"{label} 须为 1–64 位 ASCII 字母、数字、下划线或连字符，首位为字母或数字")
    return value


def require_fields(value, fields, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} 须为 JSON 对象")
    missing = [field for field in fields if not has_value(value.get(field))]
    if missing:
        raise ValueError(f"{label} 缺少具体值：{', '.join(missing)}")


def has_value(value):
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list)):
        return bool(value)
    return value is not None


def reject_secret_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if SECRET_KEY.search(key):
                raise ValueError("实例文件含凭据字段。通过 DSH 或 HIS 的现有登录方式提供账号。")
            reject_secret_keys(child)
    elif isinstance(value, list):
        for child in value:
            reject_secret_keys(child)


def read_bank():
    base = load(BANK / "任务索引.json")
    definitions = [(BANK, task) for category in base["categories"] for task in category["tasks"]]
    definitions.extend((BANK, task) for task in base["longitudinal_tasks"])
    medium = BANK / "中程候选"
    definitions.extend((medium, task) for task in load(medium / "任务索引.json")["tasks"])
    tasks = {}
    for directory, entry in definitions:
        task = load(directory / entry["file"])
        task_id = task["task_id"]
        if task_id in tasks or task_id != entry["task_id"]:
            raise ValueError(f"任务编号重复或索引不一致：{task_id}")
        tasks[task_id] = task
    return tasks, load(BANK / "运行适配.json")


def select_stage(task, rules, stage_id):
    stages = rules["stages"].get(task["task_id"], [])
    case_inputs = {field["key"]: field["description"] for field in task["case_inputs"]}
    if not stages:
        if stage_id is not None:
            raise ValueError("该任务无分阶段选项")
        return {
            "id": None, "title": task["title"], "inputs": case_inputs,
            "roles": task["roles"], "workflow": task["workflow"], "handoff": {},
            "previous": None, "prompt": task["task_prompt"],
        }
    for index, stage in enumerate(stages):
        if stage_id != stage["id"]:
            continue
        step_ids = set(stage["steps"])
        workflow = [step for step in task["workflow"] if step["step_id"] in step_ids]
        if len(workflow) != len(step_ids):
            raise ValueError("阶段配置引用了无效步骤")
        used_roles = {role for step in workflow for role in step["roles"]}
        return {
            **stage, "inputs": {key: case_inputs[key] for key in stage["inputs"]},
            "roles": [role for role in task["roles"] if role in used_roles],
            "workflow": workflow, "previous": stages[index - 1]["id"] if index else None,
        }
    raise ValueError(f"请指定阶段 --stage {' / '.join(stage['id'] for stage in stages)}")


def instance_template(task, rules, stage):
    data = {
        "instance_id": None,
        "case_inputs": dict.fromkeys(stage["inputs"]),
        "role_context": dict.fromkeys(stage["roles"]),
        "preflight": {"evidence": None},
    }
    if task["task_id"] in rules["preflight_holds"]:
        data["preflight"]["gap_resolution"] = None
    if stage["previous"]:
        data["previous_stage"] = {
            "run_id": None, "evidence": None, "outputs": dict.fromkeys(stage["handoff"]),
        }
    return data


def prepare(task, rules, stage, instance, mode, run_id, run_root):
    check_id(run_id, "运行编号")
    if (LEGACY_TRACES / run_id).exists() or (RUNS / run_id / "轨迹").exists():
        raise ValueError("该运行编号已有 GUI 轨迹，请使用新编号")
    if (LEGACY_RUNS / run_id).exists():
        raise ValueError("该运行编号已有历史试跑材料，请使用新编号")
    require_fields(instance, ("instance_id", "case_inputs", "role_context", "preflight"), "实例")
    reject_secret_keys(instance)
    instance_id = check_id(instance["instance_id"], "实例编号")
    checks = ["evidence"]
    hold = rules["preflight_holds"].get(task["task_id"])
    if hold:
        checks.append("gap_resolution")
    try:
        require_fields(instance["preflight"], checks, "试跑预检")
    except ValueError as error:
        raise ValueError(f"{error}。当前门槛：{hold}" if hold else str(error)) from None
    require_fields(instance["case_inputs"], stage["inputs"], "本阶段病例及单据材料")
    require_fields(instance["role_context"], stage["roles"], "本阶段岗位说明")
    inputs = {key: instance["case_inputs"][key] for key in stage["inputs"]}
    roles = {role: instance["role_context"][role] for role in stage["roles"]}
    for field in task["verification"].get("required_document_fields", {}).values():
        value = inputs
        for key in field["case_input_path"]:
            value = value.get(key) if isinstance(value, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"实例缺少文书字段「{field['label']}」的核验材料")

    previous = None
    handoff = {}
    if stage["previous"]:
        previous = instance.get("previous_stage")
        require_fields(previous, ("run_id", "evidence", "outputs"), "前阶段交接")
        previous_id = check_id(previous["run_id"], "前阶段运行编号")
        if previous_id == run_id:
            raise ValueError("每个阶段须使用独立的运行编号")
        prior_path = run_root / previous_id / "assessor.json"
        if not prior_path.exists() and run_root == RUNS:
            prior_path = LEGACY_RUNS / previous_id / "assessor.json"
        prior = load(prior_path)
        if (prior["task_id"], prior["instance_id"], prior["mode"], prior["stage"]) != (
            task["task_id"], instance_id, mode, stage["previous"]
        ):
            raise ValueError("前阶段的任务、实例、渠道或阶段不匹配")
        require_fields(previous["outputs"], stage["handoff"], "前阶段已核验的产物")
        handoff = {key: previous["outputs"][key] for key in stage["handoff"]}

    channel = MODES[mode]
    parts = [
        f"OpenHIS GUI 评测 {task['task_id']} · {stage['title']}",
        f"运行编号 {run_id}，模式 {channel['name']}。",
        stage["prompt"],
        f"开始时调用 {channel['start']}({json.dumps({'task_id': run_id})})。",
        channel["method"],
        "通过本机 OpenHIS 网页完成。按所给岗位、患者及单据范围操作。提交结果不明确时先回读原单据。权限或界面不符合题设时，报告阻塞及已完成的操作。",
        f"本轮结束前回读实际结果，随后调用 {channel['end']}({{}})。",
        "本轮岗位与登录后应核对的工作范围",
        dump(roles).rstrip(),
        "本轮病例与单据材料",
        dump({stage["inputs"][key]: value for key, value in inputs.items()}).rstrip(),
    ]
    if handoff:
        parts.extend(["前阶段已核验的业务标识", dump({stage["handoff"][key]: value for key, value in handoff.items()}).rstrip()])
    prompt = "\n\n".join(parts) + "\n"
    assessment = {
        "run_id": run_id, "task_id": task["task_id"], "instance_id": instance_id,
        "mode": mode, "trace_mode": channel["trace_mode"], "stage": stage["id"],
        "initial_state": task["initial_state"], "active_roles": stage["roles"],
        "case_inputs": inputs, "workflow": stage["workflow"],
        "verification": task["verification"], "preflight": instance["preflight"],
        "preflight_requirements": {"task": task.get("preflight"), "known_gap": hold},
        "event_inputs": [event for event in task.get("external_events", []) if event["before_step"] in stage.get("steps", [])],
        "previous_stage": previous,
    }
    output = run_root / run_id
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    files = {
        "dsh-prompt.txt": prompt,
        "assessor.json": dump(assessment),
        "instance.json": dump(instance),
    }
    try:
        for name, content in files.items():
            (output / name).write_text(content, encoding="utf-8")
    except OSError:
        for name in files:
            (output / name).unlink(missing_ok=True)
        output.rmdir()
        raise
    return output


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("时间须为带时区的 ISO 8601 字符串")
    result = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if result.utcoffset() is None:
        raise ValueError("时间须携带时区")
    return result


def trace_summary(path, mode, run_id, issued_at, final_readback, stopped_at):
    channel = MODES[mode]
    all_events = [parse_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not all_events or any(
        not isinstance(row, dict) for row in all_events
    ) or any(
        row["task_id"] != run_id or row["mode"] != channel["trace_mode"]
        or row["run"] != all_events[0]["run"] or row["sequence"] != index
        for index, row in enumerate(all_events, 1)
    ):
        raise ValueError("轨迹不完整，或任务编号、渠道、会话不一致")
    events = all_events
    begin = timestamp(issued_at)
    versioned = events[0].get("trace_schema") == 2
    first_action, close_action = ("open", "close") if mode == "bu" else ("start", "end")
    if versioned:
        times = [timestamp(row["at"]) for row in events]
        if events[0]["action"] != first_action or times[0] < begin or times != sorted(times):
            raise ValueError("发题时间、启动事件或轨迹时间顺序不一致")
        if final_readback is not None and (events[-1]["action"] != close_action or events[-1].get("status") == "interrupted"):
            raise ValueError("运行未正常结束。请保留实际停止时刻，按中断计量")
    if final_readback is not None:
        if not 1 <= final_readback <= len(events):
            raise ValueError("最后回读序号不在轨迹内")
        last = events[final_readback - 1]
        artifact = last.get("artifact", "")
        if (last["action"] != channel["readback"] or last.get("status") == "failed"
                or not artifact or Path(artifact).name != artifact or not (path.parent / artifact).is_file()):
            raise ValueError("指定序号须为成功、留有文件的 GUI 回读")
        digest = hashlib.sha256((path.parent / artifact).read_bytes()).hexdigest()
        if digest != last.get("sha256"):
            raise ValueError("最后回读文件与轨迹记录的 SHA-256 不一致")
        if versioned and any(row["action"] in channel["actions"] and row.get("policy_blocked") is not True
                             for row in events[final_readback:]):
            raise ValueError("选定回读之后有进一步 GUI 动作。请核对最后动作和业务状态")
        end = timestamp(last["at"])
        events = events[:final_readback]
    else:
        end = timestamp(stopped_at)
    if end < begin:
        raise ValueError("结束时间早于发题时间")
    actions, observations, unconfirmed = 0, 0, 0
    failed = []
    for row in events:
        if not begin <= timestamp(row["at"]) <= end:
            continue
        status, action = row.get("status"), row["action"]
        if status == "failed":
            failed.append(row)
        elif action == channel["readback"]:
            observations += 1
        elif action in channel["actions"]:
            if status == "dispatched" or (mode == "bu" and status is None and action in {"open", "reload"}):
                actions += 1
            else:
                unconfirmed += 1
    metrics = {
        "run_id": run_id, "mode": mode, "trace": str(path.resolve()),
        "issued_at": begin.isoformat(), "ended_at": end.isoformat(),
        "final_readback_sequence": final_readback, "elapsed_seconds": (end - begin).total_seconds(),
        "gui_actions": actions, "observations": observations, "failed_tool_calls": len(failed),
        "actions_with_unconfirmed_dispatch": unconfirmed,
    }
    policy = all_events[0].get("policy")
    if mode == "cu" and policy in CU_VISUAL_POLICIES:
        visual_actions = CU_WINDOW_ACTIONS | {"start", "end", "getCapabilities", "getApp", "listWindows", "activate", "show", "screenshot"}
        blocked = [row for row in all_events if row.get("policy_blocked") is True]
        violations = [row["sequence"] for row in all_events
                      if row["action"] not in visual_actions and row.get("policy_blocked") is not True]
        metrics.update(observation_policy=policy, policy_blocked_tool_calls=len(blocked),
                       nonvisual_dispatch_sequences=violations)
    if versioned:
        metrics["first_failed_tool"] = {key: failed[0][key] for key in ("sequence", "action", "error", "url", "policy_blocked")
                                        if key in failed[0]} if failed else None
        if mode == "cu":
            if policy != "openhis-cu-visual-v2":
                raise ValueError("CU 轨迹缺少当前纯视觉策略记录")
            if final_readback is not None and metrics["nonvisual_dispatch_sequences"]:
                raise ValueError("CU 运行出现非视觉调用。请用实际停止时刻记录该轮")
            windows = {row.get("windowId") for row in all_events if row["action"] == "screenshot" and row.get("artifact")}
            for row in all_events:
                if row["action"] not in CU_WINDOW_ACTIONS or row.get("status") != "dispatched":
                    continue
                frame = row.get("frame_sequence")
                if (not isinstance(frame, int) or not 1 <= frame < row["sequence"]
                        or all_events[frame - 1]["action"] != "screenshot" or not all_events[frame - 1].get("artifact")
                        or row.get("windowId") != all_events[frame - 1].get("windowId")):
                    raise ValueError(f"动作 {row['sequence']} 缺少对应窗口的前置截图")
            if len(windows) > 1:
                raise ValueError("同一纯视觉运行出现多个窗口的截图")
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="列出任务、阶段和已有阻塞")
    template = commands.add_parser("template", help="输出可填写的实例材料 JSON")
    ready = commands.add_parser("prepare", help="生成模型题面与独立的评测员记录")
    for command in (template, ready):
        command.add_argument("task_id")
        command.add_argument("--stage")
    ready.add_argument("--mode", choices=MODES, required=True)
    ready.add_argument("--instance", type=Path, required=True)
    ready.add_argument("--run-id", required=True)
    ready.add_argument("--run-root", type=Path, default=RUNS)
    smoke = commands.add_parser("smoke", help="生成登录页无业务写入的 DSH 冒烟题面")
    smoke.add_argument("--mode", choices=MODES, required=True)
    smoke.add_argument("--run-id", required=True)
    smoke.add_argument("--run-root", type=Path, default=RUNS)
    metrics = commands.add_parser("metrics", help="按已确认的时间窗复算单条 GUI 轨迹")
    metrics.add_argument("trace", type=Path)
    metrics.add_argument("--mode", choices=MODES, required=True)
    metrics.add_argument("--run-id", required=True)
    metrics.add_argument("--issued-at", required=True)
    end = metrics.add_mutually_exclusive_group(required=True)
    end.add_argument("--final-readback", type=int)
    end.add_argument("--stopped-at")
    args = parser.parse_args()
    try:
        if args.command == "metrics":
            check_id(args.run_id, "运行编号")
            print(dump(trace_summary(args.trace, args.mode, args.run_id, args.issued_at, args.final_readback, args.stopped_at)), end="")
            return
        tasks, rules = read_bank()
        if args.command == "smoke":
            stage = select_stage(SMOKE, rules, None)
            instance = {
                "instance_id": args.run_id,
                "case_inputs": {"entry": "http://localhost:5778/"},
                "role_context": {"未登录访客": "OpenHIS 登录页"},
                "preflight": {"evidence": "登录页连通性与 GUI 模型路由冒烟"},
            }
            print(prepare(SMOKE, rules, stage, instance, args.mode, args.run_id, args.run_root))
            return
        if args.command == "list":
            for task_id, task in tasks.items():
                stages = [stage["id"] for stage in rules["stages"].get(task_id, [])]
                print(task_id, task["title"], *stages)
                if task_id in rules["preflight_holds"]:
                    print(f"  暂缓资格核实：{rules['preflight_holds'][task_id]}")
            return
        if args.task_id not in tasks:
            raise ValueError(f"任务不存在：{args.task_id}")
        task = tasks[args.task_id]
        stage = select_stage(task, rules, args.stage)
        if args.command == "template":
            print(dump(instance_template(task, rules, stage)), end="")
        else:
            print(prepare(task, rules, stage, load(args.instance), args.mode, args.run_id, args.run_root))
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"无法完成：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
