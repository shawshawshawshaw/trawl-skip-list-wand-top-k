"""Run trials from a queue, one at a time (TRIAL_WORKERS=2 for two).

    python harness/run_trials.py JOBS_DIR MODEL=RUNS [MODEL=RUNS ...]

Every run is one Harbor job, JOBS_DIR/MODEL-N, and is never overwritten. When a
provider reports a usage limit, that provider's remaining runs are left for a later call.
STOP_AFTER_SOLVED=N ends the queue as soon as N runs of this call solved the task.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIMIT = re.compile(r'"api_error_status":429|hit your [\w-]+ limit|usage limit', re.I)
FLAGGED = re.compile(r"flagged for possible cybersecurity risk")


def status(job: Path) -> str:
    errors = ""
    for path in job.glob("*__*/agent/events.jsonl"):
        lines = path.read_text("utf-8", "replace").splitlines()
        kinds = ("result", "error", "turn.failed")
        errors += "\n".join(x for x in lines if json.loads(x).get("type") in kinds)
    if not list(job.glob("*__*/exception.txt")):
        return "valid"
    if FLAGGED.search(errors):
        return "blocked-by-provider-policy"
    return "usage-limit" if LIMIT.search(errors) else "error"


def wait_for_docker() -> None:
    while True:
        try:
            if not subprocess.run(["docker", "info"], capture_output=True, timeout=30, check=False).returncode:
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(10)


def main() -> None:
    out = Path(sys.argv[1]).resolve()
    wanted = [(m, int(n)) for m, n in (a.split("=") for a in sys.argv[2:])]
    queue = [m for i in range(max(n for _, n in wanted)) for m, n in wanted if i < n]
    lock, stopped, taken = threading.Lock(), set(), set()
    solved, enough = [], int(os.environ.get("STOP_AFTER_SOLVED", "0"))

    def worker() -> None:
        while True:
            with lock:
                if enough and len(solved) >= enough:
                    return
                model = next((m for m in queue if m.split("-")[0] not in stopped), None)
                if model is None:
                    return
                queue.remove(model)
                number = 1
                while (out / f"{model}-{number}").exists() or (model, number) in taken:
                    number += 1
                taken.add((model, number))  # Harbor creates the directory only later
                job = out / f"{model}-{number}"
                job.mkdir(parents=True)
            job.rmdir()
            cli = {"gpt": "codex", "gemini": "gemini"}.get(model.split("-")[0], "claude")
            command = ["harbor", "run", "-p", "task", "-a", "trial_agent:HostCliAgent"]
            command += ["-m", model, "--ak", f"cli={cli}", "--ak", "reasoning=high"]
            command += ["-o", str(out), "--job-name", job.name, "-y"]
            env = {**os.environ, "PYTHONPATH": str(ROOT / "harness")}
            while True:
                wait_for_docker()
                subprocess.run(command, cwd=ROOT, env=env, capture_output=True, check=False)
                if list(job.glob("*__*/agent/events.jsonl")):
                    break
                shutil.rmtree(job, ignore_errors=True)  # the container never started, no model ran
                print(job.name, "container did not start, trying again", flush=True)
                time.sleep(60)
            result = status(job)
            rewards = [json.loads(p.read_text()) for p in job.glob("*__*/verifier/reward.json")]
            print(job.name, result, *rewards, flush=True)
            solved.extend(r for r in rewards if r["resolved"] and result == "valid")
            if result == "usage-limit":
                with lock:
                    stopped.add(model.split("-")[0])

    threads = [threading.Thread(target=worker) for _ in range(int(os.environ.get("TRIAL_WORKERS", "1")))]
    for index, thread in enumerate(threads):
        thread.start()
        if index == 0:
            threading.Event().wait(3)  # let the first job create its directory
    for thread in threads:
        thread.join()
    print("not started:", queue or "none", flush=True)


if __name__ == "__main__":
    main()
