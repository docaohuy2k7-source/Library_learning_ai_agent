"""Sandbox chạy và chấm code Python / Java / C++ cho nền tảng học thư viện.

Dùng trong code Python của nhóm:
    from sandbox import verify_plan, check_submission, run_code, ensure_env, EnvSpec
"""
from .runner import run_code, RunResult
from .checker import check_example, check_submission
from .planner_check import verify_plan, verify_plan_file
from .envmanager import EnvSpec, EnvError, ensure_env, list_envs, remove_env

__all__ = ["run_code", "RunResult", "check_example", "check_submission",
           "verify_plan", "verify_plan_file",
           "EnvSpec", "EnvError", "ensure_env", "list_envs", "remove_env"]
