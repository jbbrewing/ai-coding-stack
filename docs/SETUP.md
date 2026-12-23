# Complete Linux Setup & Operations Guide

This guide walks through building the entire hybrid AI coding stack from scratch on Linux, verifying every layer (local GPU inference, cloud upstream, refusal/rate-limit routing, Tailscale HTTPS, VS Code Copilot, and GitHub Copilot CLI), and reproducing it on additional machines.

All active model IDs, effort levels, and fallback chains live in **`models.yaml`**. You never need to edit this guide or any script when upgrading models.

---

## 1. Create and Push the Private GitHub Repo

1. Create the directory structure and save all repository files:
   ```bash
   mkdir -p ~/ai-coding-stack/{docs,stack,scripts,copilot/instructions,copilot/agents}
   cd ~/ai-coding-stack
   chmod +x scripts/sync.sh scripts/bootstrap-exemplars.sh stack/start-local-model.sh
   ```
2. Verify `.gitignore` excludes `.env`, `.venv/`, and `generated/`, then initialize and push to a **private** repository:
   ```bash
   git init -b main
   git add .
   git status   # Confirm NO .env, tokens, or generated/ files are staged
   git commit -m "Initial decoupled hybrid AI coding stack"

   # Using GitHub CLI:
   gh repo create ai-coding-stack --private --source=. --remote=origin --push

   # Or with a manually created empty private repo:
   # git remote add origin git@github.com:<YOUR_USER>/ai-coding-stack.git
   # git push -u origin main
   ```

---

## 2. Install Linux Host Prerequisites

### 2.1 System Build Dependencies & CUDA Check
Confirm your NVIDIA driver and CUDA toolkit (12.8+ / 13.x for Blackwell GPUs) are working, and install standard build tools:

```bash
nvidia-smi
nvcc --version

# Debian / Ubuntu:
sudo apt update && sudo apt install -y \
  build-essential cmake git curl jq openssl python3 python3-venv libcurl4-openssl-dev

# Arch Linux:
# sudo pacman -S --needed base-devel cmake git curl jq openssl python
```

### 2.2 Build and Install `llama-server` (`llama.cpp`)
Build `llama-server` with CUDA enabled. Use `120` for RTX 50-series (Blackwell), or `native` when reproducing on another NVIDIA GPU:

```bash
git clone [https://github.com/ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) ~/src/llama.cpp
cmake -S ~/src/llama.cpp -B ~/src/llama.cpp/build \
  -DGGML_CUDA=ON \
  -DCMAKE_CUDA_ARCHITECTURES=120 \
  -DLLAMA_CURL=ON
cmake --build ~/src/llama.cpp/build --target llama-server -j"$(nproc)"
sudo install -m 0755 ~/src/llama.cpp/build/bin/llama-server /usr/local/bin/llama-server

# Verify:
llama-server --version
```

### 2.3 Install `CLIProxyAPI` (Skip If Using an Official OpenAI API Key)
Download the latest Linux release binary from `router-for-me/CLIProxyAPI` (or build from source with Go), install it to `/usr/local/bin/cliproxyapi`, and authenticate your ChatGPT Plus account:

```bash
sudo install -m 0755 ./cliproxyapi /usr/local/bin/cliproxyapi
cliproxyapi --codex-login
```

Complete the browser OAuth flow. Refreshable tokens are saved under `~/.cli-proxy-api/`. Verify with `ls -la ~/.cli-proxy-api/`.

*(If authenticating on a headless SSH server, forward the local OAuth callback port over SSH or complete `--codex-login` on a desktop session and copy `~/.cli-proxy-api/` with `chmod 700`.)*

### 2.4 Create the Python Virtual Environment
Install LiteLLM (`>=1.113.0` for current Responses API + fallback behavior) and the guard proxy dependencies inside the repo's `.venv`:

```bash
cd ~/ai-coding-stack
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install 'litellm[proxy]>=1.113.0' fastapi uvicorn httpx pyyaml

# Verify:
.venv/bin/litellm --version
```

### 2.5 Install Tailscale & Enable HTTPS Certificates
1. Install and connect Tailscale:
   ```bash
   curl -fsSL [https://tailscale.com/install.sh](https://tailscale.com/install.sh) | sh
   sudo tailscale up
   ```
2. In the **Tailscale Admin Console → DNS**:
   - Enable **MagicDNS**.
   - Enable **HTTPS Certificates** *(required for `tailscale serve --https=443`)*.
3. Record your MagicDNS hostname (`<machine-name>.<tailnet>.ts.net`):
   ```bash
   tailscale status --self --json | jq -r '.Self.DNSName | rtrimstr(".")'
   ```

### 2.6 Install GitHub Copilot CLI
```bash
curl -fsSL [https://gh.io/copilot-install](https://gh.io/copilot-install) | bash
copilot --version
```

---

## 3. Configure `.env`, Generate Configs & Bootstrap Exemplars

1. Create `.env` (never committed to Git):
   ```bash
   cd ~/ai-coding-stack
   cp .env.example .env
   chmod 600 .env
   echo "LITELLM_MASTER_KEY=sk-$(openssl rand -hex 24)"
   ${EDITOR:-nano} .env
   ```
   Fill in `LITELLM_MASTER_KEY`, `TAILSCALE_HOST`, and (if using official OpenAI API billing instead of `CLIProxyAPI`) update `CLOUD_UPSTREAM=https://api.openai.com` and `CLOUD_API_KEY=<your-openai-key>`.

2. Review `models.yaml` to confirm your current tier mappings, effort pickers, and local GGUF repo.

3. Compile all runtime configs, symlink `~/.copilot/`, and clone the 7 sparse read-only exemplar repos into `~/.local/share/code-exemplars`:
   ```bash
   cd ~/ai-coding-stack
   ./scripts/sync.sh
   ./scripts/bootstrap-exemplars.sh
   ```

4. Confirm generated artifacts exist:
   ```bash
   ls -la generated/ ~/.copilot/ ~/.local/share/code-exemplars/
   ```

---

## 4. Enable `systemd --user` Services & Publish Over Tailscale

1. Enable user lingering so services start automatically at boot (even without a desktop login):
   ```bash
   sudo loginctl enable-linger "$USER"
   systemctl --user daemon-reload
   ```

2. Start and enable the services:
   ```bash
   # With ChatGPT Plus (CLIProxyAPI):
   systemctl --user enable --now \
     ai-local-model.service \
     ai-cliproxyapi.service \
     ai-gateway-guard.service \
     ai-litellm.service

   # If using an official OpenAI API key instead, omit ai-cliproxyapi.service:
   # systemctl --user enable --now ai-local-model.service ai-gateway-guard.service ai-litellm.service
   ```

3. On the very first boot, `llama-server` downloads the GGUF specified in `models.yaml`. Watch progress until it reports listening on `127.0.0.1:11434`:
   ```bash
   journalctl --user -u ai-local-model -f
   ```

4. Publish **only** LiteLLM (`127.0.0.1:4000`) to your private Tailnet over HTTPS:
   ```bash
   tailscale serve --bg --https=443 [http://127.0.0.1:4000](http://127.0.0.1:4000)
   tailscale serve status
   ```

---

## 5. Wire VS Code Copilot & GitHub Copilot CLI

### 5.1 VS Code Copilot (Multi-Model + Thinking Effort Picker)
1. Open VS Code → `Ctrl+Shift+P` → **Chat: Manage Language Models** → **Add Models** → **Custom Endpoint**.
2. Create a group named **`Hybrid Stack`**, pick **Responses** as the API type, and paste your `LITELLM_MASTER_KEY` when prompted.
   - Doing this first stores your key in your Linux keyring as `${input:chat.lm.secret.*}` instead of plain text.
3. Merge all generated tier models (stateless `/v1/responses` + effort pickers) into VS Code's `chatLanguageModels.json` while preserving your keyring reference:
   ```bash
   cd ~/ai-coding-stack
   ./scripts/sync.sh --apply-vscode
   ```
   *(Optional: open **Chat: Manage Language Models** and click the eye icon to hide effort-pinned aliases from the main dropdown—subagents will still target them.)*
4. Add absolute paths (VS Code does **not** expand `~`) to `~/.config/Code/User/settings.json`:
   ```json
   {
     "chat.useAgentsMdFile": true,
     "chat.agentHost.byokModels.enabled": true,
     "chat.instructionsFilesLocations": {
       "/home/YOUR_USER/.copilot/instructions": true
     },
     "chat.agentFilesLocations": {
       "/home/YOUR_USER/.copilot/agents": true
     }
   }
   ```
5. Reload VS Code (`Ctrl+Shift+P` → **Developer: Reload Window**). Verify under **Chat: Open Customizations** that `global-engineering.instructions.md` and all 6 subagents appear.

### 5.2 GitHub Copilot CLI
1. Add the auto-generated environment loader to `~/.bashrc` or `~/.zshrc`:
   ```bash
   [ -f "$HOME/.config/ai-coding-stack/copilot-env.sh" ] && source "$HOME/.config/ai-coding-stack/copilot-env.sh"
   ```
2. Reload your shell and verify:
   ```bash
   source ~/.bashrc
   copilot -p "Reply with exactly: Hybrid stack online."
   ```
3. Useful interactive Copilot CLI commands:
   - `/model` — switch between tiers (`frontier-high`, `workhorse-high`, `balanced-medium`, `high-volume-low`, `local`).
   - `/agent` — invoke `Local-Scout`, `Fast-Worker`, `Balanced-Visual`, `Workhorse-Coder`, `Reviewer`, or `Critic`.
   - `/instructions` — confirm `global-engineering.instructions.md` loaded.
   - `/context` and `/compact` — monitor token pressure and compact before long-context or local fallback thresholds.

---

## 6. End-to-End Verification Checklist

Run these checks after initial setup or any major upgrade:

```bash
set -a && source ~/ai-coding-stack/.env && set +a

# 1. Confirm all systemd services are active
systemctl --user status ai-local-model ai-gateway-guard ai-litellm --no-pager

# 2. Confirm all backend ports are bound strictly to 127.0.0.1 (never 0.0.0.0)
ss -tlnp | grep -E ':(4000|8317|8318|11434)\b'

# 3. Check guard loaded your models.yaml upstream IDs
curl -sS [http://127.0.0.1:8318/health](http://127.0.0.1:8318/health) | jq .

# 4. Check local llama-server health
curl -sS [http://127.0.0.1:11434/health](http://127.0.0.1:11434/health) | jq .

# 5. Check Tailscale HTTPS + Bearer auth + model list
curl -sS "https://${TAILSCALE_HOST}/v1/models" \
  -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" | jq -r '.data[].id'

# 6. Smoke-test a cloud tier via /v1/responses
curl -sS "https://${TAILSCALE_HOST}/v1/responses" \
  -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"model":"high-volume-low","input":"Reply with OK"}' | jq .

# 7. Smoke-test the local uncensored tier (bridged through LiteLLM -> locked xhigh)
curl -sS "https://${TAILSCALE_HOST}/v1/responses" \
  -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"model":"local","input":"Reply with OK"}' | jq .

# 8. Confirm read-only permissions on exemplar repos
ls -ld ~/.local/share/code-exemplars ~/.local/share/code-exemplars/*
```

To watch fallback routing live in logs during testing:
```bash
journalctl --user -u ai-gateway-guard -u ai-litellm -f
```

---

## 7. Tuning & Switching Providers

### 7.1 Tuning Local GPU VRAM & Offload
If `--fit on` leaves desktop applications tight on VRAM or triggers slow layer offloading:
1. Inspect VRAM usage while `ai-local-model` is running:
   ```bash
   nvidia-smi
   ```
2. Edit `local_tier.extra_llama_args` in `models.yaml`—for example, replace `--fit on` with `-ngl 45` (adjust until `nvidia-smi` sits near ~14.5–15 GB on a 16 GB card), or switch `kv_cache_type: "q4_0"` if you raise `context_size` to `65536`.
3. Apply and restart the local model:
   ```bash
   ./scripts/sync.sh --restart-local
   ```

### 7.2 Switching Between ChatGPT Plus (`CLIProxyAPI`) and Official OpenAI API
- **To switch to official OpenAI API billing:**
  1. In `.env`, set `CLOUD_UPSTREAM=https://api.openai.com` and `CLOUD_API_KEY=sk-proj-...`.
  2. Disable `CLIProxyAPI` and reload:
     ```bash
     systemctl --user disable --now ai-cliproxyapi.service
     ./scripts/sync.sh
     ```
- **To re-authenticate ChatGPT Plus OAuth** if `CLIProxyAPI` logs token expiration errors:
  ```bash
  cliproxyapi --codex-login
  systemctl --user restart ai-cliproxyapi.service
  ```

---

## 8. Multi-Machine Reproduction

### 8.1 Remote Client Laptop (Uses Your GPU Host Over Tailscale)
On any secondary Linux machine on the same Tailnet (no GPU, no `llama-server`, no LiteLLM required):

```bash
git clone <your-private-repo-url> ~/ai-coding-stack
cd ~/ai-coding-stack
cp .env.example .env && chmod 600 .env
# Set LITELLM_MASTER_KEY and TAILSCALE_HOST to match your GPU host.
# CLOUD_UPSTREAM / CLOUD_API_KEY can remain placeholders on a client-only machine.
${EDITOR:-nano} .env

python3 -m venv .venv
.venv/bin/pip install pyyaml

./scripts/sync.sh --apply-vscode
./scripts/bootstrap-exemplars.sh
```

Then add the `copilot-env.sh` line to `~/.bashrc`/`~/.zshrc` and the absolute paths to `~/.config/Code/User/settings.json` (do **not** enable the `systemd` services on the client laptop).

### 8.2 Brand-New GPU Host
Follow Sections 2 through 6 in order, updating `CMAKE_CUDA_ARCHITECTURES` in Section 2.2 (e.g., `native`) and `TAILSCALE_HOST` in `.env` for the new machine.

---

## 9. Day-2 Maintenance & Project Workflow

### Upgrading Any Model Version
1. Edit only the target tier's `upstream_model` and `display_model` (or `local_tier.hf_repo`) in `models.yaml`.
2. Run:
   ```bash
   ./scripts/sync.sh --apply-vscode
   # Append --restart-local ONLY if you modified local_tier
   ```
3. Reload VS Code (`Developer: Reload Window`), commit `models.yaml`, and push to GitHub.

### Rotating `LITELLM_MASTER_KEY`
1. Update `LITELLM_MASTER_KEY` in `.env` on the GPU host and any client laptops.
2. Run `./scripts/sync.sh` on each machine.
3. In VS Code, update the stored secret under **Chat: Manage Language Models → Hybrid Stack**.

### Updating `llama.cpp` or LiteLLM
```bash
# Update llama-server:
git -C ~/src/llama.cpp pull
cmake --build ~/src/llama.cpp/build --target llama-server -j"$(nproc)"
sudo install -m 0755 ~/src/llama.cpp/build/bin/llama-server /usr/local/bin/llama-server
systemctl --user restart ai-local-model.service

# Update LiteLLM & proxy packages:
~/ai-coding-stack/.venv/bin/pip install -U 'litellm[proxy]' fastapi uvicorn httpx
systemctl --user restart ai-gateway-guard.service ai-litellm.service
```

### Refreshing Read-Only Exemplar Repos
```bash
chmod -R u+w ~/.local/share/code-exemplars
for d in ~/.local/share/code-exemplars/*/; do
  git -C "$d" pull --ff-only || true
done
chmod -R a-w ~/.local/share/code-exemplars
```

### Per-Project Instructions & Task Boundaries
- Put repository-specific build/test commands, directory maps, and architectural invariants in `./AGENTS.md` at each project root (loaded automatically by both VS Code Copilot and Copilot CLI).
- For nontrivial tasks, copy `docs/TASK_SCOPE_TEMPLATE.md` into your prompt and leave unknowns marked `UNDECIDED` so the agent clarifies before writing code.
- Keep blanket auto-approval (`--allow-all-tools` / Autopilot) disabled on untrusted repos, especially since local uncensored fallbacks do not perform cloud-side prompt-injection filtering.
