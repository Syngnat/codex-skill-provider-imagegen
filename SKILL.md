---
name: provider-imagegen
description: Generate images through the current OpenAI-compatible third-party provider configured in Codex by reading CODEX_HOME auth.json and config.toml, then streaming /v1/images/generations with curl. Use when the user asks for API fallback image generation, provider-based image generation, streaming image generation, or explicitly says not to use local Pillow compositing.
---

# Provider Image Generation

## Purpose

Use this skill to generate raster images through the user's configured third-party OpenAI-compatible provider.

This workflow is intentionally not a local image compositor. It must not use Pillow, canvas, or HTML/SVG assembly to fake a generated image. It only decodes image base64 returned by the provider and writes the resulting image file.

## Required inputs

- A generation prompt.
- A writable output path, normally under the current task's `outputs/` directory.
- Codex auth/config files:
  - `${CODEX_HOME:-$HOME/.codex}/auth.json` containing `OPENAI_API_KEY`.
  - `${CODEX_HOME:-$HOME/.codex}/config.toml` containing `model_provider` and `[model_providers.<name>].base_url`.

Never print, log, or commit the API key.

## Default workflow

1. Read `OPENAI_API_KEY` from `auth.json`; do not print it.
2. Read `model_provider` from `config.toml`.
3. Read that provider's `base_url`.
4. Build the image endpoint:
   - If `base_url` ends with `/v1`, use `<base_url>/images/generations`.
   - Otherwise use `<base_url>/v1/images/generations`.
5. Request the endpoint with `curl` in streaming mode:
   - `Authorization: Bearer $OPENAI_API_KEY`
   - `Content-Type: application/json`
   - `Accept: text/event-stream`
6. Send an OpenAI Images-compatible JSON body with streaming enabled, for example:
   - `model`: `gpt-image-2`
   - `prompt`: user prompt
   - `size`: `1024x1536`
   - `quality`: `high`
   - `output_format`: `png`
   - `n`: `1`
   - `stream`: `true`
   - `partial_images`: `2`
7. Save the raw SSE stream under `work/` for debugging.
8. Decode `image_generation.partial_image` events into `*-partial-N.png` and decode `image_generation.completed` into the final output path.
9. Verify the file type and dimensions with `file` or another metadata-only tool.

## Recommended command

```bash
python scripts/generate_image.py \
  --prompt-file work/prompt.txt \
  --out outputs/generated-image.png \
  --size 1024x1536 \
  --quality high
```

Streaming is the default. Use `--partial-images 0..3` to control preview frames.

Use `--sync` only as a fallback for providers that do not support image streaming.

## Prompt guidance

Use concise production prompts with these fields when helpful:

```text
Use case: ads-marketing
Asset type: vertical promotional poster
Primary request: <what to generate>
Scene/backdrop: <setting>
Subject: <main subject>
Style/medium: <photo, 3D, illustration, UI mockup>
Composition/framing: <layout and hierarchy>
Lighting/mood: <lighting and emotional tone>
Color palette: <palette constraints>
Text (verbatim): "<exact text>"
Constraints: readable typography; no watermark; no extra text unless requested
Avoid: misspelled text, clutter, distorted UI
```

For text-heavy images, keep in-image text short and specify verbatim text clearly.

## Failure handling

- If the provider returns 401 or 403, verify the `auth.json` key and whether the configured provider allows image generation.
- If the request hangs, use a longer timeout, for example `--timeout 300`.
- If streaming ends without `image_generation.completed`, do not invent an image. Inspect the saved `.sse` stream and report the provider's error.
- If the provider returns only a URL, download it only if the user accepts that provider behavior; the default expected contract is `b64_json`.
