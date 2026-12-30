"""Minimal host-side agent loop for Gemini on Vertex AI, with one tool: bash in the container.

    GEMINI_SA=/path/sa.json gemini_loop.py MODEL REASONING CONTAINER TOOLS_JSONL < prompt

Events go to stdout as JSON lines. The service account is read on the host and is never
printed. Spending is added up across runs in GEMINI_LEDGER and stops at GEMINI_BUDGET_USD.
"""

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import container_mcp

SCOPE = "https://www.googleapis.com/auth/cloud-platform"
RETRY = {0, 408, 429, 500, 502, 503, 504}


def emit(kind, **data):
    print(json.dumps({"type": kind, "t": round(time.time(), 1), **data}), flush=True)


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


class Vertex:
    def __init__(self, model):
        self.account = json.loads(Path(os.environ["GEMINI_SA"]).read_text("utf-8"))
        self.url = (
            f"https://aiplatform.googleapis.com/v1/projects/{self.account['project_id']}"
            f"/locations/global/publishers/google/models/{model}:generateContent"
        )
        self.token, self.expires = "", 0.0

    def bearer(self):
        if time.time() < self.expires - 600:
            return self.token
        now = int(time.time())
        account = self.account
        claims = {"iss": account["client_email"], "scope": SCOPE, "aud": account["token_uri"]}
        claims |= {"iat": now, "exp": now + 3600}
        head = {"alg": "RS256", "typ": "JWT"}
        message = b".".join(b64(json.dumps(part).encode()) for part in (head, claims))
        handle, path = tempfile.mkstemp()  # mode 0600, removed at once
        try:
            os.write(handle, account["private_key"].encode())
            os.close(handle)
            command = ["openssl", "dgst", "-sha256", "-sign", path]
            signed = subprocess.run(command, input=message, capture_output=True, check=True).stdout
        finally:
            os.unlink(path)
        grant = "urn:ietf:params:oauth:grant-type:jwt-bearer"
        form = {"grant_type": grant, "assertion": (message + b"." + b64(signed)).decode()}
        body = urllib.parse.urlencode(form).encode()
        with urllib.request.urlopen(account["token_uri"], body, timeout=30) as reply:
            self.token = json.load(reply)["access_token"]
        self.expires = now + 3600
        return self.token

    def post(self, body):
        """Return (status, reply); transport problems are status 0."""
        try:
            headers = {"Authorization": f"Bearer {self.bearer()}"}
            headers["Content-Type"] = "application/json"
            request = urllib.request.Request(self.url, json.dumps(body).encode(), headers)
            with urllib.request.urlopen(request, timeout=900) as reply:
                return 200, json.load(reply)
        except urllib.error.HTTPError as error:
            text = error.read().decode("utf-8", "replace")[:1500]
            for secret in ("project_id", "client_email"):
                text = text.replace(self.account[secret], f"<{secret}>")
            return error.code, text
        except OSError as error:
            return 0, type(error).__name__


def cost(usage):
    """Estimate in USD at list price, with cached input counted as fresh (an upper bound)."""
    prompt = usage.get("promptTokenCount", 0) + usage.get("toolUsePromptTokenCount", 0)
    output = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
    price_in, price_out = (4.0, 18.0) if prompt > 200_000 else (2.0, 12.0)
    return (prompt * price_in + output * price_out) / 1e6


def spent(ledger):
    if not ledger.exists():
        return 0.0
    return sum(json.loads(line)["usd"] for line in ledger.read_text("utf-8").splitlines())


def dearest_run(ledger):
    """The most expensive run so far, as the estimate for the next one."""
    runs = {}
    for line in ledger.read_text("utf-8").splitlines() if ledger.exists() else ():
        entry = json.loads(line)
        runs[entry["run"]] = runs.get(entry["run"], 0.0) + entry["usd"]
    return max(runs.values(), default=0.0)


def generate(vertex, body):
    for attempt in range(60):  # up to an hour: a run cut short by the provider is money lost
        status, reply = vertex.post(body)
        if status == 200:
            return reply
        emit("retry" if status in RETRY else "error", status=status, message=reply)
        if status not in RETRY:
            break
        time.sleep(min(60, 5 * 2**attempt))
    sys.exit("the model endpoint keeps failing")


def main():
    model, reasoning, container, tools_log = sys.argv[1:5]
    ledger = Path(os.environ["GEMINI_LEDGER"])
    budget = float(os.environ.get("GEMINI_BUDGET_USD", "25"))
    expected = spent(ledger) + dearest_run(ledger)
    if expected > budget:
        emit("error", message=f"this run could bring spending to {expected:.2f} USD")
        sys.exit("budget would be exceeded")
    vertex = Vertex(model)
    tool = container_mcp.TOOL
    schema = {
        "type": "OBJECT",
        "properties": {"command": {"type": "STRING"}, "timeout_sec": {"type": "INTEGER"}},
        "required": ["command"],
    }
    declaration = {"name": "bash", "description": tool["description"], "parameters": schema}
    thinking = {"thinkingLevel": reasoning.upper()}
    contents = [{"role": "user", "parts": [{"text": sys.stdin.read()}]}]
    emit("start", model=model, reasoning=reasoning)
    empty = 0
    while True:
        if spent(ledger) >= budget:
            emit("error", message=f"budget of {budget} USD reached")
            sys.exit("budget reached")
        body = {
            "contents": contents,
            "tools": [{"functionDeclarations": [declaration]}],
            "generationConfig": {"maxOutputTokens": 65536, "thinkingConfig": thinking},
        }
        reply = generate(vertex, body)
        usage = reply.get("usageMetadata", {})
        entry = {"run": os.environ.get("GEMINI_RUN", ""), "usd": cost(usage), "usage": usage}
        with ledger.open("a", encoding="utf-8") as sink:
            sink.write(json.dumps(entry) + "\n")
        candidate = (reply.get("candidates") or [{}])[0]
        content = candidate.get("content") or {}
        parts = content.get("parts") or []
        emit(
            "model",
            modelVersion=reply.get("modelVersion"),
            finishReason=candidate.get("finishReason"),
            blocked=reply.get("promptFeedback"),
            usage=usage,
            parts=[{k: v for k, v in part.items() if k != "thoughtSignature"} for part in parts],
        )
        calls = [part["functionCall"] for part in parts if "functionCall" in part]
        if not calls and any(p.get("text") and not p.get("thought") for p in parts):
            if candidate.get("finishReason") == "STOP":
                emit("result", text="".join(p.get("text", "") for p in parts))
                return
        if not calls:
            # Nothing usable (e.g. MALFORMED_FUNCTION_CALL): ask again with the same history.
            empty += 1
            if empty > 5:
                emit("error", message=f"no usable reply: {candidate.get('finishReason')}")
                sys.exit("no usable reply")
            continue
        empty = 0
        contents.append(content)  # as received, thought signatures included
        answers = []
        for call in calls:
            args, started = call.get("args") or {}, time.time()
            try:
                text = container_mcp.run(container, args)
            except Exception as error:
                text = f"tool error: {error!r}"
            with open(tools_log, "a", encoding="utf-8") as log:
                entry = {"t": started, "sec": round(time.time() - started, 2)}
                log.write(json.dumps({**entry, "args": args, "output": text}) + "\n")
            answer = {"name": call["name"], "response": {"output": text}}
            if "id" in call:
                answer["id"] = call["id"]
            answers.append({"functionResponse": answer})
        contents.append({"role": "user", "parts": answers})


if __name__ == "__main__":
    main()
