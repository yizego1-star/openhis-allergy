#!/bin/zsh
# 本地 SIM 门诊清理；每次必须核对列表并输入确认文字。
set -u
cleanup_project_dir="${0:A:h}"
python3 "$cleanup_project_dir/allergy-case-workspace/clinic_app/reset_simulated_outpatients.py" --apply
cleanup_exit_code=$?
print "按回车关闭窗口。"
read -r cleanup_close_key
exit "$cleanup_exit_code"
