#!/usr/bin/env python3
"""Generate an image through the Codex-configured provider using curl.

This script intentionally avoids OpenAI SDK dependencies and local image
compositing libraries. It reads the API key from auth.json, reads the active
provider base URL from config.toml, calls /v1/images/generations with curl, and
decodes base64 image payloads from either streaming SSE events or a synchronous
JSON response.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, Optional, Tuple


def die(message: str, code: int = 1) -> None:
    print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(code)


def default_codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()


def read_prompt(prompt: Optional[str], prompt_file: Optional[str]) -> str:
    if prompt and prompt_file:
        die("Use --prompt or --prompt-file, not both.")
    if prompt_file:
        path = Path(prompt_file)
        if not path.exists():
            die(f"Prompt file not found: {path}")
        value = path.read_text(encoding="utf-8").strip()
    elif prompt:
        value = prompt.strip()
    else:
        die("Missing prompt. Use --prompt or --prompt-file.")
    if not value:
        die("Prompt is empty.")
    return value


def read_api_key(auth_json: Path) -> str:
    if not auth_json.exists():
        die(f"auth.json not found: {auth_json}")
    try:
        data = json.loads(auth_json.read_text(encoding="utf-8"))
    except Exception as exc:
        die(f"Failed to parse auth.json: {exc}")
    key = data.get("OPENAI_API_KEY")
    if not isinstance(key, str) or not key.strip():
        die("OPENAI_API_KEY missing in auth.json.")
    return key.strip()


def parse_active_provider(config_toml: Path) -> Tuple[str, str]:
    if not config_toml.exists():
        die(f"config.toml not found: {config_toml}")
    text = config_toml.read_text(encoding="utf-8")

    provider_match = re.search(r'(?m)^\s*model_provider\s*=\s*"([^"]+)"\s*$', text)
    if not provider_match:
        die("model_provider not found in config.toml.")
    provider = provider_match.group(1)

    table_pattern = re.compile(
        rf'(?ms)^\s*\[model_providers\.{re.escape(provider)}\]\s*$(.*?)(?=^\s*\[|\Z)'
    )
    table_match = table_pattern.search(text)
    if not table_match:
        die(f"[model_providers.{provider}] not found in config.toml.")

    base_match = re.search(r'(?m)^\s*base_url\s*=\s*"([^"]+)"\s*$', table_match.group(1))
    if not base_match:
        die(f"base_url not found for provider {provider}.")
    return provider, base_match.group(1).strip()


def build_endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/v1"):
        return f"{base}/images/generations"
    return f"{base}/v1/images/generations"


def response_path_for(out_path: Path, explicit: Optional[str], *, stream: bool) -> Path:
    if explicit:
        return Path(explicit)
    work_dir = Path.cwd() / "work"
    if stream:
        return work_dir / f"{out_path.stem}-image-stream.sse"
    return work_dir / f"{out_path.stem}-image-response.json"


def parse_http_status(headers_path: Path) -> int:
    if not headers_path.exists():
        return 0
    statuses = re.findall(
        r"(?im)^HTTP/\S+\s+(\d{3})\b",
        headers_path.read_text(encoding="utf-8", errors="replace"),
    )
    return int(statuses[-1]) if statuses else 0


def image_path_with_suffix(out_path: Path, suffix: str, output_format: str) -> Path:
    ext = out_path.suffix or f".{output_format}"
    return out_path.with_name(f"{out_path.stem}{suffix}{ext}")


def write_base64_image(image_base64: str, out_path: Path, force: bool) -> None:
    if out_path.exists() and not force:
        die(f"Output already exists: {out_path} (use --force to overwrite).")
    try:
        raw = base64.b64decode(image_base64)
    except Exception as exc:
        die(f"Failed to decode image base64: {exc}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw)
    print(f"Wrote {out_path}")


def call_provider_sync(
    *,
    endpoint: str,
    api_key: str,
    payload: Dict[str, Any],
    response_out: Path,
    timeout: int,
) -> None:
    if not shutil.which("curl"):
        die("curl is required but was not found.")

    response_out.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    cmd = [
        "curl",
        "-sS",
        "--max-time",
        str(timeout),
        "-w",
        "\nHTTP_STATUS=%{http_code}\nTIME_TOTAL=%{time_total}\n",
        "-o",
        str(response_out),
        endpoint,
        "-H",
        f"Authorization: Bearer {api_key}",
        "-H",
        "Content-Type: application/json",
        "--data-binary",
        "@-",
    ]

    result = subprocess.run(cmd, input=body, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.stderr:
        print(result.stderr.decode("utf-8", errors="replace"), file=sys.stderr, end="")
    stdout = result.stdout.decode("utf-8", errors="replace")
    status_match = re.search(r"HTTP_STATUS=(\d+)", stdout)
    status = int(status_match.group(1)) if status_match else 0
    time_match = re.search(r"TIME_TOTAL=([0-9.]+)", stdout)
    elapsed = time_match.group(1) if time_match else "unknown"

    if result.returncode != 0:
        die(f"curl failed with exit code {result.returncode}. Response saved to {response_out}")
    if status < 200 or status >= 300:
        preview = ""
        if response_out.exists():
            preview = response_out.read_text(encoding="utf-8", errors="replace")[:800]
        die(f"provider returned HTTP {status} after {elapsed}s. Response: {preview}")
    print(f"Provider returned HTTP {status} in {elapsed}s. Response saved to {response_out}")


def flush_sse_event(
    *,
    event_name: Optional[str],
    data_lines: list[str],
    out_path: Path,
    output_format: str,
    force: bool,
    state: Dict[str, Any],
) -> None:
    if not data_lines:
        return
    raw_data = "\n".join(data_lines).strip()
    if not raw_data or raw_data == "[DONE]":
        return
    try:
        data = json.loads(raw_data)
    except Exception:
        state.setdefault("unparsed_events", 0)
        state["unparsed_events"] += 1
        return

    event_type = event_name or data.get("type")
    if data.get("error"):
        die(f"Provider stream error: {data['error']}")

    if event_type == "error":
        die(f"Provider stream error: {data}")

    if event_type == "image_generation.partial_image" or data.get("type") == "image_generation.partial_image":
        image_base64 = data.get("b64_json")
        if not image_base64:
            return
        idx = data.get("partial_image_index", state.get("partial_count", 0))
        partial_path = image_path_with_suffix(out_path, f"-partial-{idx}", output_format)
        write_base64_image(str(image_base64), partial_path, force)
        state["partial_count"] = int(state.get("partial_count", 0)) + 1
        return

    if event_type == "image_generation.completed" or data.get("type") == "image_generation.completed":
        image_base64 = data.get("b64_json")
        if not image_base64:
            die("image_generation.completed event did not include b64_json.")
        write_base64_image(str(image_base64), out_path, force)
        state["final_written"] = True


def call_provider_stream(
    *,
    endpoint: str,
    api_key: str,
    payload: Dict[str, Any],
    response_out: Path,
    out_path: Path,
    output_format: str,
    timeout: int,
    force: bool,
) -> None:
    if not shutil.which("curl"):
        die("curl is required but was not found.")

    response_out.parent.mkdir(parents=True, exist_ok=True)
    headers_out = response_out.with_suffix(response_out.suffix + ".headers")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    cmd = [
        "curl",
        "-sS",
        "--no-buffer",
        "--max-time",
        str(timeout),
        "-D",
        str(headers_out),
        "-o",
        "-",
        endpoint,
        "-H",
        f"Authorization: Bearer {api_key}",
        "-H",
        "Content-Type: application/json",
        "-H",
        "Accept: text/event-stream",
        "--data-binary",
        "@-",
    ]

    print(f"Streaming response to {response_out}")
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write(body.decode("utf-8"))
    proc.stdin.close()

    state: Dict[str, Any] = {"partial_count": 0, "final_written": False}
    event_name: Optional[str] = None
    data_lines: list[str] = []

    with response_out.open("w", encoding="utf-8") as log:
        for raw_line in proc.stdout:
            log.write(raw_line)
            log.flush()
            line = raw_line.rstrip("\r\n")
            if line == "":
                flush_sse_event(
                    event_name=event_name,
                    data_lines=data_lines,
                    out_path=out_path,
                    output_format=output_format,
                    force=force,
                    state=state,
                )
                event_name = None
                data_lines = []
                continue
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
                continue
            if line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())

        flush_sse_event(
            event_name=event_name,
            data_lines=data_lines,
            out_path=out_path,
            output_format=output_format,
            force=force,
            state=state,
        )

    stderr = proc.stderr.read() if proc.stderr is not None else ""
    return_code = proc.wait()
    if stderr:
        print(stderr, file=sys.stderr, end="")

    status = parse_http_status(headers_out)
    if return_code != 0:
        die(f"curl failed with exit code {return_code}. Stream saved to {response_out}")
    if status and (status < 200 or status >= 300):
        preview = response_out.read_text(encoding="utf-8", errors="replace")[:800]
        die(f"provider returned HTTP {status}. Stream saved to {response_out}. Response: {preview}")
    if not state.get("final_written"):
        preview = response_out.read_text(encoding="utf-8", errors="replace")[:800]
        die(f"stream ended without image_generation.completed. Stream saved to {response_out}. Response: {preview}")

    print(
        f"Stream completed. Partials: {state.get('partial_count', 0)}. "
        f"Final image: {out_path}"
    )


def decode_image(response_out: Path, out_path: Path, force: bool) -> None:
    if out_path.exists() and not force:
        die(f"Output already exists: {out_path} (use --force to overwrite).")
    try:
        data = json.loads(response_out.read_text(encoding="utf-8"))
    except Exception as exc:
        die(f"Failed to parse provider response: {exc}")

    if data.get("error"):
        die(f"Provider error: {data['error']}")

    items = data.get("data")
    if not isinstance(items, list) or not items:
        die(f"Missing data[] in provider response. Keys: {list(data.keys())}")
    first = items[0]
    if not isinstance(first, dict):
        die("data[0] is not an object.")
    b64_json = first.get("b64_json")
    if not isinstance(b64_json, str) or not b64_json:
        die(f"Missing data[0].b64_json. data[0] keys: {list(first.keys())}")

    write_base64_image(b64_json, out_path, force)


def main() -> int:
    codex_home = default_codex_home()
    parser = argparse.ArgumentParser(description="Generate an image through the Codex provider.")
    parser.add_argument("--prompt")
    parser.add_argument("--prompt-file")
    parser.add_argument("--out", default="outputs/generated-image.png")
    parser.add_argument("--model", default="gpt-image-2")
    parser.add_argument("--size", default="1024x1536")
    parser.add_argument("--quality", default="high")
    parser.add_argument("--output-format", default="png")
    parser.add_argument("--n", type=int, default=1)
    parser.add_argument("--partial-images", type=int, default=2, help="Number of streamed partial images, 0-3.")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--auth-json", default=str(codex_home / "auth.json"))
    parser.add_argument("--config", default=str(codex_home / "config.toml"))
    parser.add_argument("--base-url", help="Override provider base_url from config.toml.")
    parser.add_argument("--response-out", help="Where to save the raw provider response JSON.")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Print request metadata without calling curl.")
    parser.add_argument("--sync", action="store_true", help="Use the old synchronous request mode.")
    args = parser.parse_args()

    prompt = read_prompt(args.prompt, args.prompt_file)
    out_path = Path(args.out)
    stream = not args.sync
    if args.partial_images < 0 or args.partial_images > 3:
        die("--partial-images must be between 0 and 3.")
    response_out = response_path_for(out_path, args.response_out, stream=stream)
    api_key = read_api_key(Path(args.auth_json))

    if args.base_url:
        provider = "override"
        base_url = args.base_url
    else:
        provider, base_url = parse_active_provider(Path(args.config))
    endpoint = build_endpoint(base_url)

    payload = {
        "model": args.model,
        "prompt": prompt,
        "size": args.size,
        "quality": args.quality,
        "output_format": args.output_format,
        "n": args.n,
    }
    if stream:
        payload["stream"] = True
        payload["partial_images"] = args.partial_images

    print(f"Using provider: {provider}")
    print(f"Request URL: {endpoint}")
    print(f"Mode: {'stream' if stream else 'sync'}")
    if args.dry_run:
        dry_payload = dict(payload)
        dry_payload["prompt"] = f"<prompt len={len(prompt)}>"
        print(json.dumps(dry_payload, ensure_ascii=False, indent=2))
        print(f"Response path: {response_out}")
        print(f"Output path: {out_path}")
        return 0
    if stream:
        call_provider_stream(
            endpoint=endpoint,
            api_key=api_key,
            payload=payload,
            response_out=response_out,
            out_path=out_path,
            output_format=args.output_format,
            timeout=args.timeout,
            force=args.force,
        )
    else:
        call_provider_sync(
            endpoint=endpoint,
            api_key=api_key,
            payload=payload,
            response_out=response_out,
            timeout=args.timeout,
        )
        decode_image(response_out, out_path, args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
