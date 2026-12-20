#!/opt/homebrew/bin/python3
"""Open a Kimi K3 coding session in the current directory."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API = "https://openrouter.ai/api/v1"
MODEL = "moonshotai/kimi-k3"
HOSTS = ("Moonshot AI", "Z.AI", "CoreWeave", "Together", "DeepInfra")
BINARY = Path(__file__).resolve().parent / "node_modules/.bin/opencode"
ENV_FILE = Path.home() / "agent-landmines/.env"


def credentials():
    value = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not value and ENV_FILE.is_file():
        for line in ENV_FILE.read_text().splitlines():
            name, _, raw = line.strip().removeprefix("export ").partition("=")
            if name.strip() == "OPENROUTER_API_KEY":
                value = raw.strip().strip("'\"")
                break
    if not value:
        raise RuntimeError("Set OPENROUTER_API_KEY before starting Kimi.")
    return value


def choose_host():
    with urlopen(f"{API}/models/{MODEL}/endpoints", timeout=15) as response:
        endpoints = json.load(response)["data"]["endpoints"]
    for host in HOSTS:
        for ep in endpoints:
            if (ep["provider_name"] == host and ep["status"] == 0
                    and "tools" in ep.get("supported_parameters", [])):
                return host, ep["tag"].split("/")[0]
    raise RuntimeError("No configured Kimi K3 provider is currently serving tools.")


class RouterError(ValueError):
    """Expose the upstream error without logging prompts or raw provider payloads."""
    def __init__(self, chunk, http_status=None):
        info = chunk.get("error")
        if not isinstance(info, dict):
            info = {}
        code = str(info.get("code") or http_status or "unknown")
        self.status = http_status or (int(code) if re.fullmatch(r"[45]\d\d", code) else 502)
        if not re.fullmatch(r"[a-zA-Z0-9._-]{1,60}", code):
            code = "unknown"
        meta = info.get("metadata")
        meta = meta if isinstance(meta, dict) else {}
        message = info.get("message")
        message = message if isinstance(message, str) else "Request failed"
        message = " ".join(message.split())[:300]
        message = re.sub(r"(?i)(?:bearer\s+|sk-)[^\s]+", "[redacted]", message)
        # Raw errors may include a copy of the input. Only extract known categories.
        raw = str(meta.get("raw", ""))[:4096].lower()
        for terms, label in [
            (("context_length_exceeded", "context length", "too many tokens"), "context length"),
            (("content_filter", "content filter", "moderation", "high risk", "sensitive content"), "content filtering"),
            (("rate_limit", "rate limit", "too many requests"), "rate limit"),
            (("insufficient", "credit balance"), "quota or credits"),
            (("timed out", "timeout"), "timeout"),
            (("overloaded", "capacity"), "capacity"),
        ]:
            if any(term in raw for term in terms):
                message += f" ({label})"
                break
        for tag in (chunk.get("error_type"), info.get("type"), chunk.get("id")):
            if isinstance(tag, str) and re.fullmatch(r"[\w.-]{1,100}", tag) and tag not in message:
                message += f" [{tag}]"
        super().__init__(f"OpenRouter {code} · {message}")

    @classmethod
    def from_http(cls, exc):
        try:
            chunk = json.loads(exc.read(65536))
        except (ValueError, OSError):
            chunk = {}
        return cls(chunk if isinstance(chunk, dict) else {}, exc.code)


def verified_stream(response, host):
    """Hold initial SSE events until OpenRouter identifies the serving host."""
    pending = []
    verified = False
    for line in response:
        if line.startswith(b"data:"):
            data = line[5:].strip()
            if data == b"[DONE]":
                if not verified:
                    raise ValueError("Missing serving provider.")
                yield line + b"\n"
                return
            if data:
                chunk = json.loads(data)
                if chunk.get("error"):
                    raise RouterError(chunk)
                if chunk.get("provider"):
                    if chunk["provider"] != host:
                        raise ValueError("Unexpected serving provider.")
                    verified = True
        if not verified:
            pending.append(line)
            if len(pending) > 1024:
                raise ValueError("Missing serving provider.")
            continue
        if pending:
            yield b"".join(pending)
            pending.clear()
        yield line
    raise ValueError("Incomplete response.")


class Gateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions" or not secrets.compare_digest(
                self.headers.get("Authorization", ""), "Bearer " + self.server.token):
            self.send_error(403)
            return
        started = False
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            if body.get("model") != MODEL or not body.get("stream") or "models" in body:
                self.send_error(400, "Only streaming Kimi K3 requests are enabled.")
                return
            body["provider"] = {"only": [self.server.slug], "allow_fallbacks": False}
            request = Request(API + "/chat/completions", data=json.dumps(body).encode(),
                              headers={"Authorization": "Bearer " + self.server.key,
                                       "Content-Type": "application/json",
                                       "Accept": "text/event-stream"})
            with urlopen(request, timeout=300) as response:
                for line in verified_stream(response, self.server.host_name):
                    if not started:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                        started = True
                    self.wfile.write(line)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, ValueError) as exc:
            if isinstance(exc, HTTPError):
                exc = RouterError.from_http(exc)
            status = exc.status if isinstance(exc, RouterError) else 502
            detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            detail = detail.replace(self.server.key, "[redacted]").replace(self.server.token, "[redacted]")
            error = json.dumps({"error": {"code": status, "message": detail}}).encode()
            if started:
                self.wfile.write(b"data: " + error + b"\n\n")
            else:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-c", "--continue", dest="resume", action="store_true",
                        help="Continue the previous OpenCode session")
    parser.add_argument("--check", action="store_true", help="Check login and route without generating text")
    parser.add_argument("prompt", nargs="?", help="Optional initial request")
    args = parser.parse_args()
    key = credentials()
    host, slug = choose_host()
    if args.check:
        with urlopen(Request(API + "/key", headers={"Authorization": "Bearer " + key}), timeout=15) as response:
            if not json.load(response).get("data"):
                raise RuntimeError("OpenRouter key check failed.")
        print(f"OpenRouter authenticated. Selected {MODEL} via {host}.")
        return 0
    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
        server.host_name, server.slug, server.key = host, slug, key
        server.token = secrets.token_hex(32)
        model = "openrouter/" + MODEL
        config = {
            "enabled_providers": ["openrouter"], "model": model, "small_model": model,
            "autoupdate": False, "share": "disabled",
            "provider": {"openrouter": {"whitelist": [MODEL], "options": {
                "apiKey": server.token, "baseURL": f"http://127.0.0.1:{server.server_port}/v1"}}},
            "permission": {"bash": "ask", "external_directory": "ask",
                           "read": {"*": "allow", "*.env": "deny", "*.env.*": "deny",
                                    "*.env.example": "allow"}},
        }
        env = dict(os.environ, OPENROUTER_API_KEY=server.token,
                   OPENCODE_CONFIG_CONTENT=json.dumps(config))
        command = [str(BINARY), "--pure", "--model", model, "--agent", "build"]
        if args.resume:
            command.append("--continue")
        if args.prompt:
            command.extend(["--prompt", args.prompt])
        print(f"Kimi K3 via {host} · {Path.cwd()}", flush=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            return subprocess.call(command, env=env)
        finally:
            server.shutdown()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (RuntimeError, OSError, URLError, ValueError) as error:
        sys.exit(f"kimi: {error}")
