"""Harbor agent that lets a host-side model CLI work inside the trial container.

    PYTHONPATH=harness harbor run -p task -a trial_agent:HostCliAgent \
        -m claude-opus-5-5 --ak cli=claude -k 3 -n 1 -o runs/harbor

The CLI (Claude Code, Codex, or gemini_loop.py for Vertex) gets exactly one tool, container_mcp.py's `bash`,
which runs `docker exec` in the trial container. Logs land in the trial's agent/ dir.
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from harbor.agents.base import BaseAgent

MCP = Path(__file__).with_name("container_mcp.py")
PREAMBLE = (
    "You are working on a software task inside a container. Your only way to act is the MCP tool "
    "`bash` of the server `container` (it may be listed as a deferred tool); it runs in /app. Work "
    "autonomously until the task is complete, nobody will answer questions.\n\n"
)


class HostCliAgent(BaseAgent):
    def __init__(self, *args, cli="claude", reasoning="high", **kwargs):
        super().__init__(*args, **kwargs)
        self.cli = cli
        self.reasoning = reasoning

    @staticmethod
    def name():
        return "host-cli"

    def version(self):
        return "1"

    async def setup(self, environment):
        base = await environment.exec(
            "cp -r /app /tmp/.app_before && cat /etc/hostname", timeout_sec=900
        )
        self.container = (base.stdout or "").strip()
        # With a shared network namespace the hostname is not the container id: use compose labels.
        listed = subprocess.run(
            ["docker", "ps", "--format", "{{.ID}} {{.Names}}"],
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        wanted = environment.session_id.lower()
        found = [r.split()[0] for r in listed if wanted in r.lower() and "-main-" in r.lower()]
        if len(found) != 1:
            raise RuntimeError(f"cannot identify trial container for {wanted}: {listed}")
        self.container = found[0]

    def command(self, tools_log, cwd):
        args = [str(MCP), self.container, str(tools_log)]
        if self.cli == "claude":
            server = {"command": sys.executable, "args": args}
            return [
                "claude", "-p", "--model", self.model_name, "--effort", self.reasoning,
                "--setting-sources", "", "--strict-mcp-config",
                "--mcp-config", json.dumps({"mcpServers": {"container": server}}),
                "--tools", "", "--allowedTools", "mcp__container__bash",
                "--no-session-persistence", "--output-format", "stream-json", "--verbose",
            ]
        if self.cli == "gemini":
            loop = str(Path(__file__).with_name("gemini_loop.py"))
            return [sys.executable, loop, self.model_name, self.reasoning, *args[1:]]
        cmd = [
            "codex", "exec", "--json", "--ephemeral", "--ignore-user-config",
            "--skip-git-repo-check", "-s", "read-only", "-m", self.model_name,
        ]
        for feature in (
            "shell_tool", "unified_exec", "multi_agent", "apps", "plugins",
            "remote_plugin", "image_generation",
        ):
            cmd += ["--disable", feature]
        for setting in (
            f'model_reasoning_effort="{self.reasoning}"',
            'web_search="disabled"',
            f"mcp_servers.container.command={json.dumps(sys.executable)}",
            f"mcp_servers.container.args={json.dumps(args)}",
            "mcp_servers.container.required=true",
            "mcp_servers.container.tool_timeout_sec=660",
            'mcp_servers.container.default_tools_approval_mode="approve"',
        ):
            cmd += ["-c", setting]
        if self.model_name == "gpt-5.6-sol":
            # Served by a third-party relay (grsai): the operator's own Codex account no longer has this model.
            base = os.environ["GPT_BASE_URL"]  # an OpenAI-compatible /v1 address
            for setting in (
                'model_provider="relay"', 'model_providers.relay.name="relay"',
                f"model_providers.relay.base_url={json.dumps(base)}",
                'model_providers.relay.wire_api="responses"',
                "model_providers.relay.request_max_retries=6",
                "model_providers.relay.stream_max_retries=10",
            ):
                cmd += ["-c", setting]
        return [*cmd, "-"]

    async def run(self, instruction, environment, context):
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        logs = self.logs_dir.resolve()
        with tempfile.TemporaryDirectory(prefix="trial-") as cwd:
            env = dict(os.environ)
            if self.cli == "codex":
                # Fresh home without the operator's personal AGENTS.md; sign-in is linked, not copied.
                home = Path(cwd, "home")
                home.mkdir()
                (home / "auth.json").symlink_to(Path.home() / ".codex/auth.json")
                env["CODEX_HOME"] = str(home)
            if self.cli == "gemini":
                env.setdefault("GEMINI_SA", str(Path.home() / ".config/gemini/sa.json"))
                ledger = Path(__file__).resolve().parent.parent / "runs/gemini-usage.jsonl"
                env.setdefault("GEMINI_LEDGER", str(ledger))
                env["GEMINI_RUN"] = environment.session_id
            work = Path(cwd, "work")
            work.mkdir()
            with open(logs / "events.jsonl", "wb") as out, open(logs / "stderr.txt", "wb") as err:
                proc = await asyncio.create_subprocess_exec(
                    *self.command(logs / "tools.jsonl", work),
                    cwd=work, env=env, stdin=subprocess.PIPE, stdout=out, stderr=err,
                )
                try:
                    await proc.communicate((PREAMBLE + instruction).encode())
                finally:
                    if proc.returncode is None:
                        proc.kill()
                    diff = await environment.exec(
                        "diff -ruN -x target -x __pycache__ /tmp/.app_before /app; true",
                        timeout_sec=900,
                    )
                    (logs / "final.diff").write_text(diff.stdout or "", encoding="utf-8")
        if proc.returncode:
            raise RuntimeError(f"{self.cli} exited with {proc.returncode}, see stderr.txt")


class OverlayAgent(BaseAgent):
    """Copy a directory over /app, to grade a prepared (wrong) solution."""

    def __init__(self, *args, overlay, **kwargs):
        super().__init__(*args, **kwargs)
        self.overlay = Path(overlay)

    @staticmethod
    def name():
        return "overlay"

    def version(self):
        return "1"

    async def setup(self, environment):
        pass

    async def run(self, instruction, environment, context):
        await environment.upload_dir(self.overlay, "/tmp/overlay")
        await environment.exec("cp -R /tmp/overlay/. /app/", timeout_sec=900)
