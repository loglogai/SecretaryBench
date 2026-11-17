"""The one container image every task runs in.

    uv run python -m secretarybench.image    # build it if missing, print its tag

Tasks name this image as their `docker_image`, so Harbor starts containers
from it and never builds. That matters for disk: Harbor's Apple container
backend otherwise rebuilds the image for every trial, and the image builder
keeps what each build leaves behind (tens of MB per trial, in a disk file
allowed to grow past the size of the drive).

Nothing task-specific is in the image. A task's tools and numbers reach the
tool server as arguments, from the task's own task.toml.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
TOOL_SERVER = PACKAGE / "tool_server.py"
SERVER_DIR = "/opt/secretarybench"
REPOSITORY = "secretarybench-env"

# Keep in step with `version` in the matching file under configs/.
CLAUDE_CODE_VERSION = "2.1.322"
CODEX_VERSION = "0.169.0"

# python3 runs the scorer and the tool server; node/npm/curl/procps are what
# Harbor's agent installers look for. Harnesses under test are baked in at
# pinned versions: Harbor skips its own install when it finds the pinned
# version, which takes per-trial setup from minutes to seconds.
DOCKERFILE = f"""\
FROM node:22-slim

RUN apt-get update \\
 && apt-get install -y --no-install-recommends python3 curl ca-certificates procps git \\
 && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL https://downloads.claude.ai/claude-code-releases/bootstrap.sh \\
  | bash -s -- {CLAUDE_CODE_VERSION}
ENV PATH="/root/.local/bin:${{PATH}}"

RUN npm install -g @openai/codex@{CODEX_VERSION}

COPY tool_server.py {SERVER_DIR}/

WORKDIR /app
"""


def tag() -> str:
    """The image name tasks refer to. It changes whenever the contents would."""
    digest = hashlib.sha256(DOCKERFILE.encode() + TOOL_SERVER.read_bytes()).hexdigest()
    return f"{REPOSITORY}:{digest[:12]}"


def _cli() -> str:
    for name in ("container", "docker"):
        if shutil.which(name):
            return name
    raise SystemExit("need Apple `container` or `docker` to build the task image")


def exists(name: str) -> bool:
    return subprocess.run([_cli(), "image", "inspect", name], capture_output=True).returncode == 0


def build() -> str:
    """Build the image unless it is already there. Returns its tag."""
    name = tag()
    if exists(name):
        return name
    cli = _cli()
    with tempfile.TemporaryDirectory() as context:
        (Path(context) / "Dockerfile").write_text(DOCKERFILE)
        shutil.copy(TOOL_SERVER, Path(context) / "tool_server.py")
        subprocess.run([cli, "build", "-t", name, context], check=True, stdout=sys.stderr)
    if cli == "container":
        # The builder is only needed for the build above; without this its
        # cache stays on disk until the next change to the image.
        for action in ("stop", "delete"):
            subprocess.run([cli, "builder", action], capture_output=True)
    return name


def main() -> None:
    print(build())


if __name__ == "__main__":
    main()
