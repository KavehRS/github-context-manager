# xAI Grok API Setup Guide

**GitHub Context Manager** uses xAI's official **Responses API** (`POST https://api.x.ai/v1/responses`) with `grok-4.7` as the default configurable model.

## Configured Capabilities

- **Endpoint**: `https://api.x.ai/v1/responses` (configurable to `https://us.api.x.ai/v1` for US regional processing).
- **Default Model**: `grok-4.7` (configurable in `config/context-manager.yaml`, via `GCM_GROK_MODEL`, or workflow input `model`).
- **Structured Outputs**: Strict JSON Schema (`text.format.type = "json_schema"`, `strict = true`) validated locally by Pydantic models.
- **Prompt Caching**: Automatic prefix caching enhanced with deterministic `prompt_cache_key` and `x-grok-conv-id` routing headers.
- **Zero-Data-Retention Posture**: `store: false` by default so repository excerpts are not retained on xAI servers.
- **Cost & Token Tracking**: Tracks `input_tokens`, `cached_input_tokens`, `output_tokens`, `reasoning_tokens`, xAI `cost_in_usd_ticks`, and enforces `execution.max_cost_usd_per_run` (default `$2.50`).

## Step 1: Create an xAI API Key

1. Open: `https://console.x.ai/`
2. Sign in to your xAI account / team workspace.
3. Verify billing/credits are active under **Billing** (`https://console.x.ai/team/default/billing`).
4. Navigate to **API Keys** (`https://console.x.ai/team/default/api-keys`).
5. Click **`Create API key`**:
   - **Name**: `github-context-manager-prod`
   - **Model access**: Ensure `grok-4.7` (or all models) is permitted.
   - **Endpoint access**: Ensure `/v1/responses` and `/v1/models` are permitted.
   - Optional: set a monthly spend cap in the xAI Console as an additional safeguard alongside `max_cost_usd_per_run`.
6. Copy the generated key (`xai-...`) immediately; it will only be shown once.

## Step 2: Store as GitHub Actions Secret

1. Open: `https://github.com/KavehRS/github-context-manager/settings/secrets/actions`
2. Click **`New repository secret`**:
   - **Name**: `XAI_API_KEY`
   - **Secret**: paste your `xai-...` key.
3. Click **`Add secret`**.

Never commit `XAI_API_KEY` into source code, YAML configuration, or workflow files.

## Step 3: Verify Connectivity

Locally (without consuming inference tokens):

```bash
export XAI_API_KEY="xai-..."
gcm validate-deployment --check-live
```

Success criteria:
- `env_xai_api_key` reports `passed: true`.
- `live_xai_api` reports `passed: true` (`xAI API key validated successfully against /v1/models.`).
