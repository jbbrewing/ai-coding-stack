# Hybrid AI Coding Stack (Linux + Tailscale + VS Code Copilot + Copilot CLI)

Reproducible Linux stack exposing four cloud capability tiers (`frontier`, `workhorse`, `balanced`, `high-volume`) plus a local uncensored GPU tier (`local`, locked to high reasoning) behind a single authenticated **Tailscale HTTPS** Responses API gateway.

## Why Everything Lives in `models.yaml`

No scripts, agent files, or docs hardcode concrete model versions. All active upstream models, effort pickers, context caps, and fallback chains are defined in **`models.yaml`**. Running `./scripts/sync.sh` compiles `models.yaml` + `.env` into:
- `generated/litellm_config.yaml` (router, rate-limit step-downs, direct refusal failover)
- `generated/guard_models.json` (effort pinning, clamping, local reasoning lock)
- `generated/local-model.env` (`llama-server` parameters)
- `generated/MODEL_ROUTING.md` → symlinked to `~/.copilot/MODEL_ROUTING.md`
- `generated/chatLanguageModels.json` (VS Code Copilot BYOK config)
- `~/.copilot/providers.json` + `~/.config/ai-coding-stack/copilot-env.sh` (Copilot CLI)
- `~/.config/systemd/user/ai-*.service` (Linux background services)

## Architecture

```text
VS Code Copilot (/v1/responses, stateless) ──┐
GitHub Copilot CLI (/v1/responses)         ──┼──► Tailscale HTTPS (:443)
                                             │         │
                                             │         ▼
                                             │  LiteLLM Router (127.0.0.1:4000)
                                             │   • Rate-limit step-down across cloud tiers -> local
                                             │   • Direct policy-refusal failover -> local
                                             │   • /v1/responses -> /v1/chat/completions bridge for local
                                             │         │
                       ┌─────────────────────┴─────────┴────────────────────┐
                       ▼ (/cloud/v1/*)                                      ▼ (/local/v1/*)
           gateway_guard.py (:8318)                             gateway_guard.py (:8318)
            • Effort pinning & tier clamping                     • Locks local reasoning effort
            • Intercepts HTTP 200 soft refusals -> HTTP 400      • Strips unsupported cloud params
                       │                                                    │
                       ▼                                                    ▼
           Cloud Upstream (:8317 CLIProxyAPI                    llama-server (:11434)
           or official OpenAI API)                               • Base uncensored local GGUF
```

## Updating Models (15-Second Upgrade)

1. Edit `models.yaml` (e.g., change `workhorse.upstream_model` and `display_model`).
2. Run:
   ```bash
   ./scripts/sync.sh --apply-vscode
   # Add --restart-local ONLY if you changed local_tier in models.yaml
   ```
3. Reload VS Code (`Developer: Reload Window`), commit, and push.

## Reproducing on a Fresh Linux Machine

> **Full walkthrough:** See [`docs/SETUP.md`](docs/SETUP.md) for step-by-step Linux prerequisites, CUDA/Tailscale setup, VS Code keyring wiring, end-to-end verification tests, VRAM tuning, and multi-machine reproduction. Use [`docs/TASK_SCOPE_TEMPLATE.md`](docs/TASK_SCOPE_TEMPLATE.md) to scope nontrivial coding tasks.

1. Install prerequisites: CUDA + `llama-server`, `cliproxyapi`, Python 3.11+, Tailscale, VS Code, GitHub Copilot CLI.
2. Clone and configure:
   ```bash
   git clone <your-private-repo-url> ~/ai-coding-stack
   cd ~/ai-coding-stack
   cp .env.example .env && $EDITOR .env
   python3 -m venv .venv
   .venv/bin/pip install 'litellm[proxy]>=1.113.0' fastapi uvicorn httpx pyyaml
   chmod +x scripts/sync.sh scripts/bootstrap-exemplars.sh stack/start-local-model.sh
   ```
3. Authenticate ChatGPT Plus (skip if using an official OpenAI API key in `.env`):
   ```bash
   cliproxyapi --codex-login
   ```
4. Sync configs, bootstrap read-only exemplar repos, and enable services:
   ```bash
   ./scripts/sync.sh --apply-vscode
   ./scripts/bootstrap-exemplars.sh
   sudo loginctl enable-linger "$USER"
   systemctl --user enable --now ai-local-model ai-cliproxyapi ai-gateway-guard ai-litellm
   tailscale serve --bg --https=443 [http://127.0.0.1:4000](http://127.0.0.1:4000)
   ```
5. Source Copilot CLI env vars in `~/.bashrc` or `~/.zshrc`:
   ```bash
   [ -f "$HOME/.config/ai-coding-stack/copilot-env.sh" ] && source "$HOME/.config/ai-coding-stack/copilot-env.sh"
   ```
