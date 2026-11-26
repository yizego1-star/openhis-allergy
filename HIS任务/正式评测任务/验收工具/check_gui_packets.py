"""Exercise GUI task packet generation for every bank item and phase."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gui_runner import MODES, instance_template, load, prepare, read_bank, select_stage


def sample_instance(task, rules, stage, run_id, previous_run):
    instance = instance_template(task, rules, stage)
    instance["instance_id"] = run_id
    instance["case_inputs"] = dict.fromkeys(stage["inputs"], "仅用于题面生成回归")
    instance["role_context"] = {role: "用于回归的岗位范围" for role in stage["roles"]}
    for rule in task["verification"].get("required_document_fields", {}).values():
        *parents, field = rule["case_input_path"]
        target = instance["case_inputs"]
        for parent in parents:
            if not isinstance(target.get(parent), dict):
                target[parent] = {}
            target = target[parent]
        target[field] = "仅用于文书字段验收示例"
    instance["preflight"] = {
        "evidence": "题面生成回归",
        "gap_resolution": "仅验证适配器的输入校验",
    }
    if stage["previous"]:
        instance["previous_stage"] = {
            "run_id": previous_run,
            "evidence": "上一阶段题面生成回归",
            "outputs": dict.fromkeys(stage["handoff"], "回归用交接编号"),
        }
    return instance


def check_packets():
    tasks, rules = read_bank()
    packets = []
    with TemporaryDirectory(prefix="openhis-gui-packets-") as work:
        for task_id, task in tasks.items():
            phases = [phase["id"] for phase in rules["stages"].get(task_id, [])] or [None]
            for mode, channel in MODES.items():
                run_id = f"PACKET-CHECK-{task_id}-{mode}"
                previous_run = None
                for number, phase in enumerate(phases, 1):
                    stage = select_stage(task, rules, phase)
                    instance = sample_instance(task, rules, stage, run_id, previous_run)
                    current_run = f"{run_id}-{number}"
                    output = prepare(task, rules, stage, instance, mode, current_run, Path(work))
                    packet = load(output / "assessor.json")
                    prompt = (output / "dsh-prompt.txt").read_text(encoding="utf-8")
                    if (
                        packet["verification"] != task["verification"]
                        or packet["stage"] != phase
                        or packet["trace_mode"] != channel["trace_mode"]
                        or load(output / "instance.json") != instance
                        or stage["prompt"] not in prompt
                        or current_run not in prompt
                        or channel["start"] not in prompt
                        or channel["end"] not in prompt
                        or "native_slot_id" in prompt
                    ):
                        raise ValueError(f"{task_id} {mode} {phase or 'single'} 生成的运行材料不一致")
                    packets.append({"task_id": task_id, "mode": mode, "phase": phase})
                    previous_run = current_run
    return {"task_count": len(tasks), "packet_count": len(packets), "packets": packets}


if __name__ == "__main__":
    print(json.dumps(check_packets(), ensure_ascii=False, indent=2))
