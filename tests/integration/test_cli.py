"""P5 测试：CLI 命令（check / run / resume / approve / export / serve）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_engine.cli import build_parser, main
from tests.conftest import TEST_DB_URL, TEST_SCHEMA

SIMPLE_YAML = """
name: cli_simple
steps:
  - id: s1
    type: tool
    params: {tool: add, args: {a: 1, b: 2}}
  - id: s2
    type: tool
    params: {tool: add, args: {a: "{{ steps.s1.output.sum }}", b: 10}}
"""

APPROVAL_YAML = """
name: cli_hitl
steps:
  - id: gate
    type: approval
    params: {title: 确认}
  - id: done
    type: tool
    params: {tool: echo, args: {ok: true}}
"""


@pytest.fixture()
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """隔离的 CLI 环境：临时数据库与 Trace 目录。"""
    monkeypatch.setenv("AICODING_L3_DATABASE_URL", TEST_DB_URL)
    monkeypatch.setenv("AICODING_L3_DB_SCHEMA", TEST_SCHEMA)
    monkeypatch.setenv("AICODING_TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("AICODING_RETRY_BACKOFF_SECONDS", "0")
    return tmp_path


def _write_workflow(tmp_path: Path, text: str, name: str = "wf.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_parser_commands_and_flags() -> None:
    """CLI 参数解析器支持全部子命令。"""
    parser = build_parser()
    assert parser.parse_args(["check"]).command == "check"
    run_args = parser.parse_args(["run", "a.yaml", "--input", '{"x":1}', "--json"])
    assert run_args.workflow == "a.yaml" and run_args.json is True
    serve_args = parser.parse_args(["serve", "--port", "8399"])
    assert serve_args.port == 8399
    assert parser.parse_args(["resume", "run_1"]).run_id == "run_1"
    approve_args = parser.parse_args(
        ["approve", "run_1", "gate", "--decision", "reject", "--comment", "no"]
    )
    assert approve_args.decision == "reject"
    assert parser.parse_args(["export", "run_1", "-o", "out.json"]).output == "out.json"


def test_main_requires_command() -> None:
    """缺少子命令时 argparse 报错退出。"""
    with pytest.raises(SystemExit):
        main([])


def test_check_command_passes(cli_env: Path, capsys) -> None:
    """wf check 环境检查通过并输出各项状态。"""
    code = main(["check"])
    captured = capsys.readouterr()
    assert code == 0
    assert "配置加载成功" in captured.out
    assert "存储初始化成功" in captured.out
    assert "Trace 目录可用" in captured.out


def test_run_command_completes_workflow(cli_env: Path, capsys) -> None:
    """wf run 本地运行 YAML 工作流并打印执行轨迹。"""
    wf_file = _write_workflow(cli_env, SIMPLE_YAML)
    code = main(["run", str(wf_file)])
    captured = capsys.readouterr()
    assert code == 0
    assert "status: COMPLETED" in captured.out
    assert "s1" in captured.out and "s2" in captured.out


def test_run_command_json_output_and_inputs(cli_env: Path, capsys) -> None:
    """wf run --json 输出完整 JSON；--input 传入参数。"""
    wf_file = _write_workflow(cli_env, SIMPLE_YAML)
    code = main(["run", str(wf_file), "--input", '{"order": "A1"}', "--json"])
    captured = capsys.readouterr()
    assert code == 0
    data = json.loads(captured.out)
    assert data["run"]["status"] == "COMPLETED"
    assert data["run"]["context"]["inputs"] == {"order": "A1"}


def test_run_command_invalid_yaml_returns_1(cli_env: Path, capsys) -> None:
    """wf run 遇到非法 YAML 返回退出码 1。"""
    bad = _write_workflow(cli_env, "name: x\nsteps:\n  - id: a\n   type: tool\n",
                          "bad.yaml")
    code = main(["run", str(bad)])
    captured = capsys.readouterr()
    assert code == 1
    assert "工作流解析失败" in captured.err


def test_run_command_invalid_input_json_returns_1(cli_env: Path, capsys) -> None:
    """wf run --input 非法 JSON 返回退出码 1。"""
    wf_file = _write_workflow(cli_env, SIMPLE_YAML)
    code = main(["run", str(wf_file), "--input", "{not json"])
    captured = capsys.readouterr()
    assert code == 1
    assert "inputs 不是合法 JSON" in captured.err


def test_approve_and_resume_via_cli(cli_env: Path, capsys) -> None:
    """wf run 遇到审批挂起；wf approve 后完成；wf resume 可续跑。"""
    wf_file = _write_workflow(cli_env, APPROVAL_YAML, "approval.yaml")
    code = main(["run", str(wf_file), "--json"])
    captured = capsys.readouterr()
    assert code == 0
    detail = json.loads(captured.out)
    assert detail["run"]["status"] == "SUSPENDED"
    run_id = detail["run"]["run_id"]
    assert detail["pending_approvals"]

    code = main(["approve", run_id, "gate", "--decision", "approve",
                 "--comment", "同意", "--approver", "bob", "--json"])
    captured = capsys.readouterr()
    assert code == 0
    approved = json.loads(captured.out)
    assert approved["run"]["status"] == "COMPLETED"
    assert any(s["step_id"] == "done" for s in approved["steps"])


def test_resume_command(cli_env: Path, capsys) -> None:
    """wf resume 对挂起运行返回保持挂起（退出码 0）。"""
    wf_file = _write_workflow(cli_env, APPROVAL_YAML, "approval.yaml")
    main(["run", str(wf_file), "--json"])
    detail = json.loads(capsys.readouterr().out)
    run_id = detail["run"]["run_id"]

    code = main(["resume", run_id, "--json"])
    resumed = json.loads(capsys.readouterr().out)
    assert code == 0
    assert resumed["run"]["status"] == "SUSPENDED"

    code = main(["resume", "run_missing00000000"])
    assert code == 1


def test_approve_missing_run_returns_1(cli_env: Path, capsys) -> None:
    """wf approve 对不存在的运行返回退出码 1。"""
    code = main(["approve", "run_missing00000000", "gate", "--decision", "approve"])
    captured = capsys.readouterr()
    assert code == 1
    assert "[FAIL]" in captured.err


def test_export_command_to_file(cli_env: Path, capsys) -> None:
    """wf export 导出运行明细到文件。"""
    wf_file = _write_workflow(cli_env, SIMPLE_YAML)
    main(["run", str(wf_file), "--json"])
    run_id = json.loads(capsys.readouterr().out)["run"]["run_id"]

    out_file = cli_env / "export.json"
    code = main(["export", run_id, "-o", str(out_file)])
    assert code == 0
    capsys.readouterr()
    assert out_file.exists()
    exported = json.loads(out_file.read_text(encoding="utf-8"))
    assert exported["run_id"] == run_id
    assert len(exported["steps"]) == 2

    code = main(["export", run_id])
    stdout = capsys.readouterr().out
    assert code == 0
    assert json.loads(stdout)["run_id"] == run_id

    assert main(["export", "run_missing00000000"]) == 1


def test_serve_command_boots_http_server(cli_env: Path, monkeypatch) -> None:
    """wf serve 在指定端口启动 HTTP 服务并响应 /healthz。"""
    import socket
    import subprocess
    import sys
    import time

    import httpx

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    env = {
        **__import__("os").environ,
        "DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
        "AICODING_TRACE_DIR": str(cli_env / "traces"),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "workflow_engine", "serve", "--host", "127.0.0.1",
         "--port", str(port)],
        env=env, cwd=str(Path(__file__).resolve().parents[2]),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.time() + 20
        ok = False
        while time.time() < deadline:
            try:
                response = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1.0)
                if response.status_code == 200 and response.json()["status"] == "ok":
                    ok = True
                    break
            except Exception:
                time.sleep(0.2)
        assert ok, "服务未在预期时间内启动 /healthz"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_python_module_entry_invokes_cli() -> None:
    """`python -m workflow_engine --help` 可执行。"""
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-m", "workflow_engine", "--help"],
        capture_output=True, text=True,
        cwd=str(Path(__file__).resolve().parents[2]),
    )
    assert proc.returncode == 0
    assert "wf" in proc.stdout or "workflow" in proc.stdout.lower()
