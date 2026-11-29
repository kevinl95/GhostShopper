"""AgentCore Runtime entry point for the Buyer.

Environment (set by the CDK stack): NOVA_ACT_SECRET_ARN, GS_REGION.
`search` returns `JobStatus(state="running")` at once and runs in a worker thread registered
with `add_async_task`, so `/ping` reports HealthyBusy while it works. `status` returns the
job's current JobStatus.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from pydantic import ValidationError

from ghostshopper.buyer.runtime.jobs import Job, JobRunner
from ghostshopper.buyer.runtime.session import BrowserSession
from ghostshopper.buyer.schemas import BuyerRequest, JobStatus
from ghostshopper.common import install_redaction

log = logging.getLogger("ghostshopper.buyer")

SECRET_PLACEHOLDER = "REPLACE_WITH_NOVA_ACT_API_KEY"  # set by the CDK stack


def bootstrap_nova_act_key(environ: Any = os.environ, secrets_client: Any = None) -> None:
    """Export NOVA_ACT_API_KEY from Secrets Manager if it is not already set. Never logs it."""
    if environ.get("NOVA_ACT_API_KEY"):
        return
    arn = environ.get("NOVA_ACT_SECRET_ARN")
    if not arn:
        raise RuntimeError("neither NOVA_ACT_API_KEY nor NOVA_ACT_SECRET_ARN is set")
    if secrets_client is None:
        import boto3

        region = environ.get("GS_REGION") or environ.get("AWS_REGION")
        secrets_client = boto3.client("secretsmanager", region_name=region)
    value = secrets_client.get_secret_value(SecretId=arn).get("SecretString", "").strip()
    if not value or value == SECRET_PLACEHOLDER:
        raise RuntimeError("the Nova Act API key secret has no key yet; store the key first")
    environ["NOVA_ACT_API_KEY"] = value


def prepare_playwright_node(environ: Any = os.environ) -> str:
    """Make sure Playwright's bundled Node.js can run; return a short status for the log.

    The AgentCore Python runtime lacks libatomic.so.1, which the bundled Node needs. The Buyer
    zip ships it in `ghostshopper_libs/`; Node is started through a wrapper script that adds
    that directory to LD_LIBRARY_PATH for Node only (Playwright honours PLAYWRIGHT_NODEJS_PATH).
    The wrapper lives in /tmp because the code directory may be read-only.
    """
    import shlex
    import stat
    import subprocess
    from pathlib import Path

    if environ.get("PLAYWRIGHT_NODEJS_PATH"):
        node = Path(environ["PLAYWRIGHT_NODEJS_PATH"])
    else:
        try:
            import playwright  # type: ignore[import-not-found]
        except ImportError:
            return "playwright not installed"
        bundled = Path(playwright.__file__).parent / "driver" / "node"
        if not bundled.exists():
            return f"bundled node missing at {bundled}"
        libs = Path(__file__).resolve().parents[3] / "ghostshopper_libs"
        wrapper = Path("/tmp/ghostshopper-node")
        lib_path = shlex.quote(str(libs))
        wrapper.write_text(
            "#!/bin/sh\n"
            f"LD_LIBRARY_PATH={lib_path}${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}} "
            f'exec {shlex.quote(str(bundled))} "$@"\n'
        )
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        environ["PLAYWRIGHT_NODEJS_PATH"] = str(wrapper)
        node = wrapper
    try:
        out = subprocess.run([str(node), "--version"], capture_output=True, text=True, timeout=20)
        detail = (out.stdout or out.stderr).strip().splitlines()[:2]
        return f"node {node}: exit {out.returncode} {' | '.join(detail)}"
    except OSError as exc:
        return f"node {node}: cannot run ({exc})"


def session_for(request: BuyerRequest) -> BrowserSession:
    return BrowserSession(
        region=os.environ.get("GS_REGION") or os.environ["AWS_REGION"],
        name=f"gs-{request.order_id[:16]}-search",
    )


def handle(runner: JobRunner, payload: Any) -> dict[str, Any]:
    try:
        request = BuyerRequest.model_validate(payload)
    except ValidationError as exc:
        return {"error": "invalid_request", "detail": f"{exc.error_count()} validation errors"}
    if request.action == "status":
        assert request.job_id is not None
        status = runner.status(request.job_id)
        if status is None:
            status = JobStatus(
                job_id=request.job_id,
                state="failed",
                error_code="buyer_error",
                error_detail="unknown job (runtime session restarted)",
            )
        return status.model_dump(mode="json")
    return runner.start(request).model_dump(mode="json")


def build_app() -> Any:
    from bedrock_agentcore.runtime import BedrockAgentCoreApp

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    install_redaction()  # reads secret values from the environment at log time
    bootstrap_nova_act_key()
    log.info("playwright driver check: %s", prepare_playwright_node())

    app = BedrockAgentCoreApp()

    def on_start(job: Job) -> int:
        return int(app.add_async_task(f"buyer-{job.request.action}", {"job_id": job.job_id}))

    def on_done(job: Job, task_id: Any) -> None:
        if task_id is not None:
            app.complete_async_task(task_id)

    runner = JobRunner(session_for, on_start=on_start, on_done=on_done)

    def invoke(payload: Any, context: Any = None) -> dict[str, Any]:
        return handle(runner, payload)

    app.entrypoint(invoke)
    return app


if __name__ == "__main__":
    build_app().run()
