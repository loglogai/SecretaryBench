"""Harbor agents with harness-specific setup that Harbor's own agents lack."""

from __future__ import annotations

import copy
import os
from pathlib import Path

from harbor.agents.installed.codex import Codex

# Where the patched model catalog goes inside the container.
REMOTE_CODEX_CATALOG = "/opt/secretarybench/codex-model-catalog.json"
CATALOG_ENV = "SECRETARYBENCH_CODEX_CATALOG"

# Codex's config.toml for "code execution off". What is left afterwards is
# `apply_patch`, `request_user_input`, the MCP resource readers, and the task's
# own tools. Checked on Codex 0.163.0 and 0.169.0 by pointing Codex at a
# stand-in endpoint and reading the tools in the request it sends; check again
# after changing the pinned version, since new releases add built-in tools.
CODEX_NO_EXEC_CONFIG = {
    "model_catalog_json": REMOTE_CODEX_CATALOG,
    "features": {
        # Harbor passes --enable unified_exec; with shell_tool off there is
        # still no shell.
        "shell_tool": False,
        "apps": False,
        "image_generation": False,
        "view_image": False,
        "goals": False,
        "sleep_tool": False,
        "tool_suggest": False,
        "skill_search": False,
        "browser_use": False,
        "browser_use_external": False,
        "computer_use": False,
        "plugins": False,
        "remote_plugin": False,
        "plugin_sharing": False,
    },
    # No sub-agent tools. Codex 0.169.0 deprecated `features.multi_agent` for
    # this and warns twice per run when it is set.
    "agents": {"enabled": False},
}


class CodexDirect(Codex):
    """Codex with code execution off and direct tool calls.

    This is not how Codex ships. Its model catalog marks current models
    `code_mode_only`: every tool call is a JavaScript script the model writes,
    which is code execution. Codex has no config key for that, only a
    replacement catalog file (`model_catalog_json`). scripts/run-codex.sh
    writes a patched catalog on the host and names it in an environment
    variable; this agent copies it into the container and points Codex at it,
    with the shell and the other built-in tools switched off.
    """

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("config", copy.deepcopy(CODEX_NO_EXEC_CONFIG))
        kwargs.setdefault("web_search", "disabled")
        super().__init__(*args, **kwargs)

    async def run(self, instruction, environment, context) -> None:
        catalog = os.environ.get(CATALOG_ENV, "")
        if not Path(catalog).is_file():
            raise RuntimeError(
                f"{CATALOG_ENV} must name the patched Codex model catalog; "
                "run through scripts/run-codex.sh, which writes it"
            )
        await environment.upload_file(catalog, REMOTE_CODEX_CATALOG)
        await super().run(instruction, environment, context)
