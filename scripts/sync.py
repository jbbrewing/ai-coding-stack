#!/usr/bin/env python3
"""Compile models.yaml + .env into all gateway, Copilot, VS Code, and systemd configs."""

import json
import os
import pathlib
import shlex
import shutil
import sys
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
GEN_DIR = REPO_ROOT / "generated"
HOME = pathlib.Path.home()


def load_dotenv(path: pathlib.Path) -> dict[str, str]:
    env = dict(os.environ)
    if not path.exists():
        sys.exit(f"Missing {path}. Run: cp .env.example .env and fill in your values.")
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def write_secret(path: pathlib.Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o600)


def main() -> None:
    apply_vscode = "--apply-vscode" in sys.argv
    env = load_dotenv(REPO_ROOT / ".env")
    for req in ("LITELLM_MASTER_KEY", "TAILSCALE_HOST", "CLOUD_UPSTREAM", "CLOUD_API_KEY"):
        if not env.get(req):
            sys.exit(f"Missing required key {req} in .env")

    cfg = yaml.safe_load((REPO_ROOT / "models.yaml").read_text(encoding="utf-8"))
    cloud_tiers: dict = cfg["cloud_tiers"]
    local: dict = cfg["local_tier"]
    routing: dict = cfg["routing"]

    GEN_DIR.mkdir(parents=True, exist_ok=True)

    # 1. generated/guard_models.json
    guard_cfg = {
        "cloud_by_upstream": {
            spec["upstream_model"]: {
                "tier": tier,
                "default_effort": spec["default_effort"],
                "clamp_efforts": spec.get("clamp_efforts") or {},
            }
            for tier, spec in cloud_tiers.items()
        },
        "local": {
            "alias": local["alias"],
            "locked_reasoning_effort": local["locked_reasoning_effort"],
        },
    }
    (GEN_DIR / "guard_models.json").write_text(json.dumps(guard_cfg, indent=2) + "\n", encoding="utf-8")

    # 2. generated/local-model.env
    local_env = "\n".join([
        f"LOCAL_ALIAS={shlex.quote(local['alias'])}",
        f"LOCAL_HF_REPO={shlex.quote(local['hf_repo'])}",
        f"LOCAL_CONTEXT_SIZE={int(local['context_size'])}",
        f"LOCAL_KV_CACHE_TYPE={shlex.quote(local['kv_cache_type'])}",
        f"LOCAL_EXTRA_ARGS={shlex.quote(local['extra_llama_args'])}",
        "",
    ])
    (GEN_DIR / "local-model.env").write_text(local_env, encoding="utf-8")

    # 3. generated/cliproxyapi.config.yaml
    cliproxy_cfg = {
        "host": "127.0.0.1",
        "port": 8317,
        "auth-dir": "~/.cli-proxy-api",
        "api-keys": [env["CLOUD_API_KEY"]],
        "remote-management": {"allow-remote": False},
    }
    write_secret(GEN_DIR / "cliproxyapi.config.yaml", yaml.safe_dump(cliproxy_cfg, sort_keys=False))

    # 4. generated/litellm_config.yaml
    model_list = []
    policy_fallbacks = []
    all_cli_models = []

    for tier, spec in cloud_tiers.items():
        upstream = spec["upstream_model"]
        # Base interactive alias (preserves client effort picker)
        model_list.append({
            "model_name": tier,
            "litellm_params": {
                "model": f"openai/{upstream}",
                "api_base": "http://127.0.0.1:8318/cloud/v1",
                "api_key": "os.environ/CLOUD_API_KEY",
            },
        })
        policy_fallbacks.append({tier: [local["alias"]]})

        # Effort-pinned aliases for subagents, CLI, and step-down chains
        for effort in spec["pinned_efforts"]:
            alias = f"{tier}-{effort}"
            model_list.append({
                "model_name": alias,
                "litellm_params": {
                    "model": f"openai/{upstream}@{effort}",
                    "api_base": "http://127.0.0.1:8318/cloud/v1",
                    "api_key": "os.environ/CLOUD_API_KEY",
                },
            })
            policy_fallbacks.append({alias: [local["alias"]]})
            all_cli_models.append(alias)

    # Local uncensored model (custom_openai bridges /v1/responses -> /v1/chat/completions)
    model_list.append({
        "model_name": local["alias"],
        "litellm_params": {
            "model": f"custom_openai/{local['alias']}",
            "api_base": "http://127.0.0.1:8318/local/v1",
            "api_key": "sk-local-dummy",
        },
        "model_info": {"supports_mid_conversation_system": False},
    })
    all_cli_models.append(local["alias"])

    rate_fallbacks = [{k: v} for k, v in routing["rate_limit_fallbacks"].items()]

    litellm_cfg = {
        "model_list": model_list,
        "litellm_settings": {"drop_params": True},
        "router_settings": {
            "num_retries": 0,
            "max_fallbacks": int(routing.get("max_fallbacks", 5)),
            "content_policy_fallbacks": policy_fallbacks,
            "fallbacks": rate_fallbacks,
        },
        "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"},
    }
    (GEN_DIR / "litellm_config.yaml").write_text(yaml.safe_dump(litellm_cfg, sort_keys=False), encoding="utf-8")

    # 5. generated/MODEL_ROUTING.md (agent-readable spec card, always matches models.yaml)
    rows = []
    for tier, spec in cloud_tiers.items():
        ids = ", ".join([f"`{tier}`"] + [f"`{tier}-{e}`" for e in spec["pinned_efforts"]])
        rows.append(
            f"| **{spec['label']}** | `{spec['upstream_model']}` ({spec['display_model']}) "
            f"| {ids} | {spec['effort_scaling']} | {spec['role']} | {spec['tradeoffs']} |"
        )
    rows.append(
        f"| **{local['label']}** | `{local['hf_repo']}` ({local['display_model']}) "
        f"| `{local['alias']}` | {local['effort_scaling']} | {local['role']} | {local['tradeoffs']} |"
    )

    routing_md = "\n".join([
        "# Subagent Model Routing Guide",
        "",
        "*(Auto-generated from `models.yaml` — edit `models.yaml` and run `./scripts/sync.sh` to update.)*",
        "",
        "You are running on the **Frontier** tier (`high` effort). Handle core planning, heavy multi-file debugging, architecture, and deep research directly. Delegate subagents by choosing the lightest tier that reliably meets the quality bar:",
        "",
        "| Tier | Active Model | Gateway Aliases | Effort Scaling | Role & Best For | Trade-offs & Guardrails |",
        "|---|---|---|---|---|---|",
        *rows,
        "",
        "## Routing & Fallback Rules",
        "- **Prompt caching & context hygiene:** Keep static system prompts and tool definitions stable at the top for maximum cache-hit savings. Use **Local** (`Local-Scout`) to scout large repos and emit a compact `handoff.md` rather than pushing cloud prompts past 272k tokens.",
        "- **Non-urgent & async jobs:** When running against an official OpenAI API key, route overnight reviews, bulk test generation, and large migrations to discounted background completion windows (`2h`/`8h`, reusing `continuation_id`) or the Batch API instead of real-time calls.",
        "- **Rate-limit / quota fallback (automated in LiteLLM):** Step down across cloud tiers first (`frontier-high` → `frontier-medium` → `workhorse-high` → `high-volume-max`), then fall back to `local` in grounded micro-task mode with exact files and error traces injected inline.",
        "- **Policy-refusal fallback (automated in LiteLLM + `gateway_guard.py`):** Never retry other cloud tiers from the same provider. Use split execution—handle benign scaffolding on **Frontier** and route *only* the refused subtask directly to `local` (pure base uncensored weights) with all needed context supplied inline.",
        "",
    ])
    (GEN_DIR / "MODEL_ROUTING.md").write_text(routing_md, encoding="utf-8")

    # 6. Copilot CLI: ~/.copilot/providers.json + ~/.config/ai-coding-stack/copilot-env.sh
    base_url = f"https://{env['TAILSCALE_HOST']}/v1"
    providers_json = {
        "providers": [{
            "name": "hybrid",
            "type": "openai",
            "baseUrl": base_url,
            "wireApi": "responses",
            "apiKey": env["LITELLM_MASTER_KEY"],
        }],
        "models": [
            {"id": m, "provider": "hybrid", "modelId": m}
            for m in all_cli_models
        ],
    }
    write_secret(HOME / ".copilot" / "providers.json", json.dumps(providers_json, indent=2) + "\n")

    copilot_env = "\n".join([
        "# Auto-generated by ai-coding-stack/scripts/sync.py",
        'export COPILOT_PROVIDER_TYPE="openai"',
        f'export COPILOT_PROVIDER_BASE_URL="{base_url}"',
        f'export COPILOT_PROVIDER_API_KEY="{env["LITELLM_MASTER_KEY"]}"',
        'export COPILOT_PROVIDER_WIRE_API="responses"',
        f'export COPILOT_MODEL="{routing["default_cli_model"]}"',
        "",
    ])
    write_secret(HOME / ".config" / "ai-coding-stack" / "copilot-env.sh", copilot_env)

    # 7. VS Code chatLanguageModels.json (Responses API, stateless, per-model URL + effort pickers)
    responses_url = f"{base_url}/responses"
    vscode_path = HOME / ".config" / "Code" / "User" / "chatLanguageModels.json"
    existing_api_key_ref = env["LITELLM_MASTER_KEY"]
    existing_groups = []
    if vscode_path.exists():
        try:
            existing_groups = json.loads(vscode_path.read_text(encoding="utf-8"))
            for grp in existing_groups:
                if grp.get("name") == "Hybrid Stack" and grp.get("apiKey"):
                    existing_api_key_ref = grp["apiKey"]
                    break
        except Exception:
            existing_groups = []

    vscode_models = []
    for tier, spec in cloud_tiers.items():
        vscode_models.append({
            "id": tier,
            "name": f"{spec['label']} — {spec['display_model']} (Effort Picker)",
            "url": responses_url,
            "apiType": "responses",
            "statefulResponses": False,
            "toolCalling": True,
            "vision": bool(spec["vision"]),
            "maxInputTokens": int(spec["max_input_tokens"]),
            "maxOutputTokens": int(spec["max_output_tokens"]),
            "supportsReasoningEffort": spec["picker_efforts"],
            "reasoningEffortFormat": "responses",
        })
        for effort in spec["pinned_efforts"]:
            vscode_models.append({
                "id": f"{tier}-{effort}",
                "name": f"{spec['label']} — {spec['display_model']} ({effort})",
                "url": responses_url,
                "apiType": "responses",
                "statefulResponses": False,
                "toolCalling": True,
                "vision": bool(spec["vision"]),
                "maxInputTokens": int(spec["max_input_tokens"]),
                "maxOutputTokens": int(spec["max_output_tokens"]),
            })

    vscode_models.append({
        "id": local["alias"],
        "name": f"{local['label']} — {local['display_model']} ({local['locked_reasoning_effort']})",
        "url": responses_url,
        "apiType": "responses",
        "statefulResponses": False,
        "toolCalling": True,
        "vision": bool(local["vision"]),
        "maxInputTokens": int(local["max_input_tokens"]),
        "maxOutputTokens": int(local["max_output_tokens"]),
    })

    hybrid_group = {
        "name": "Hybrid Stack",
        "vendor": "customendpoint",
        "apiKey": existing_api_key_ref,
        "apiType": "responses",
        "models": vscode_models,
    }
    write_secret(GEN_DIR / "chatLanguageModels.json", json.dumps([hybrid_group], indent=2) + "\n")

    if apply_vscode:
        vscode_path.parent.mkdir(parents=True, exist_ok=True)
        if vscode_path.exists():
            shutil.copy2(vscode_path, vscode_path.with_suffix(".json.bak"))
        merged = [g for g in existing_groups if g.get("name") != "Hybrid Stack"]
        merged.append(hybrid_group)
        write_secret(vscode_path, json.dumps(merged, indent=2) + "\n")
        print(f"Updated {vscode_path} (backup saved to {vscode_path.with_suffix('.json.bak')})")

    # 8. Linux systemd --user unit files
    systemd_dir = HOME / ".config" / "systemd" / "user"
    systemd_dir.mkdir(parents=True, exist_ok=True)
    venv_bin = REPO_ROOT / ".venv" / "bin"
    env_file = REPO_ROOT / ".env"
    cliproxy_bin = shutil.which(env.get("CLIPROXYAPI_BIN", "cliproxyapi")) or env.get("CLIPROXYAPI_BIN", "cliproxyapi")

    units = {
        "ai-local-model.service": f"""[Unit]
Description=Local Uncensored Model (llama-server)
After=network-online.target

[Service]
Type=simple
WorkingDirectory={REPO_ROOT}
EnvironmentFile={env_file}
ExecStart={REPO_ROOT}/stack/start-local-model.sh
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
""",
        "ai-cliproxyapi.service": f"""[Unit]
Description=CLIProxyAPI ChatGPT Plus OAuth Bridge
After=network-online.target

[Service]
Type=simple
WorkingDirectory={REPO_ROOT}
ExecStart={cliproxy_bin} --config {GEN_DIR}/cliproxyapi.config.yaml
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
""",
        "ai-gateway-guard.service": f"""[Unit]
Description=AI Gateway Guard (Effort Pinning, Soft-Refusal Guard, Local xhigh Lock)
After=network-online.target

[Service]
Type=simple
WorkingDirectory={REPO_ROOT}
EnvironmentFile={env_file}
ExecStart={venv_bin}/uvicorn stack.gateway_guard:app --host 127.0.0.1 --port 8318
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
""",
        "ai-litellm.service": f"""[Unit]
Description=LiteLLM Unified AI Router
After=network-online.target ai-gateway-guard.service ai-local-model.service

[Service]
Type=simple
WorkingDirectory={REPO_ROOT}
EnvironmentFile={env_file}
ExecStart={venv_bin}/litellm --config {GEN_DIR}/litellm_config.yaml --host 127.0.0.1 --port 4000
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
""",
    }
    for name, body in units.items():
        (systemd_dir / name).write_text(body, encoding="utf-8")

    print("Sync complete.")


if __name__ == "__main__":
    main()
