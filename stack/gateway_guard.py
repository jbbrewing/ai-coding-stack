import json
import os
import pathlib
import re
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
import httpx

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
GUARD_CFG_PATH = pathlib.Path(
    os.getenv("GUARD_MODELS_JSON", str(REPO_ROOT / "generated" / "guard_models.json"))
)
CLOUD_UPSTREAM = os.getenv("CLOUD_UPSTREAM", "http://127.0.0.1:8317").rstrip("/")
CLOUD_API_KEY = os.getenv("CLOUD_API_KEY", "sk-local-cliproxy")
LOCAL_UPSTREAM = os.getenv("LOCAL_UPSTREAM", "http://127.0.0.1:11434").rstrip("/")
BUFFER_CHARS = int(os.getenv("REFUSAL_BUFFER_CHARS", "220"))

VALID_EFFORTS = {"none", "low", "medium", "high", "xhigh", "max"}
TOOL_ITEM_TYPES = {"function_call", "custom_tool_call", "mcp_call"}

REFUSAL_RE = re.compile(
    r"^\s*(?:"
    r"i(?:'m| am)\s+sorry[,.]?\s+(?:but\s+)?i\s+(?:can(?:'t|not)|am\s+unable\s+to)|"
    r"i\s+(?:can(?:'t|not)|won't|will\s+not|am\s+unable\s+to)\s+(?:assist|help|comply|fulfill|provide|generate|write|create)|"
    r"sorry[,.]?\s+i\s+(?:can(?:'t|not)|am\s+unable\s+to)|"
    r"i\s+must\s+refuse|"
    r"that\s+request\s+(?:violates|goes\s+against)"
    r")",
    re.IGNORECASE,
)


def load_guard_cfg() -> dict:
    return json.loads(GUARD_CFG_PATH.read_text(encoding="utf-8"))


GUARD_CFG = load_guard_cfg()
app = FastAPI()


@app.get("/health")
async def health():
    return {"status": "ok", "models_loaded": list(GUARD_CFG.get("cloud_by_upstream", {}).keys())}


def policy_error(reason: str) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={
            "error": {
                "message": f"Policy refusal routed to local fallback ({reason})",
                "type": "invalid_request_error",
                "code": "content_policy_violation",
            }
        },
    )


def looks_like_refusal(text: str, finish_reason: str | None = None, refusal_field: str | None = None) -> bool:
    if finish_reason == "content_filter" or refusal_field:
        return True
    return bool(REFUSAL_RE.search(text or ""))


def normalize_cloud_model_and_effort(body: dict, api_mode: str) -> dict:
    raw_model = str(body.get("model", ""))
    pinned_effort = None
    if "@" in raw_model:
        base_model, suffix = raw_model.rsplit("@", 1)
        if suffix in VALID_EFFORTS:
            body["model"] = base_model
            pinned_effort = suffix
    else:
        base_model = raw_model

    spec = GUARD_CFG.get("cloud_by_upstream", {}).get(base_model, {})
    default_effort = spec.get("default_effort")
    clamp_map = spec.get("clamp_efforts") or {}

    if api_mode == "responses":
        reasoning = dict(body.get("reasoning") or {})
        effort = pinned_effort or reasoning.get("effort") or default_effort
        if effort in clamp_map:
            effort = clamp_map[effort]
        if effort:
            reasoning["effort"] = effort
            body["reasoning"] = reasoning
        body.pop("reasoning_effort", None)
    else:
        effort = pinned_effort or body.get("reasoning_effort") or default_effort
        if effort in clamp_map:
            effort = clamp_map[effort]
        if effort:
            body["reasoning_effort"] = effort

    return body


@app.post("/cloud/v1/responses")
async def proxy_cloud_responses(request: Request):
    body = normalize_cloud_model_and_effort(await request.json(), api_mode="responses")
    headers = {
        "Authorization": f"Bearer {CLOUD_API_KEY}",
        "Content-Type": "application/json",
    }

    if not body.get("stream", False):
        async with httpx.AsyncClient(timeout=300.0) as client:
            r = await client.post(f"{CLOUD_UPSTREAM}/v1/responses", headers=headers, json=body)
        if r.status_code != 200:
            try:
                return JSONResponse(status_code=r.status_code, content=r.json())
            except Exception:
                return JSONResponse(status_code=r.status_code, content={"error": {"message": r.text}})
        data = r.json()
        if data.get("status") == "incomplete" and (data.get("incomplete_details") or {}).get("reason") == "content_filter":
            return policy_error("responses content_filter")
        text_acc = ""
        saw_tool_call = False
        for item in data.get("output") or []:
            if item.get("type") in TOOL_ITEM_TYPES:
                saw_tool_call = True
            elif item.get("type") == "message":
                for part in item.get("content") or []:
                    if part.get("type") == "refusal" or part.get("refusal"):
                        return policy_error("responses refusal part")
                    if part.get("type") == "output_text":
                        text_acc += part.get("text") or ""
        if not saw_tool_call and looks_like_refusal(text_acc):
            return policy_error("responses non-stream soft refusal")
        return JSONResponse(status_code=200, content=data)

    client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=15.0))
    req = client.build_request("POST", f"{CLOUD_UPSTREAM}/v1/responses", headers=headers, json=body)
    resp = await client.send(req, stream=True)

    if resp.status_code != 200:
        err_bytes = await resp.aread()
        await resp.aclose()
        await client.aclose()
        try:
            err_json = json.loads(err_bytes)
        except Exception:
            err_json = {"error": {"message": err_bytes.decode(errors="ignore")}}
        return JSONResponse(status_code=resp.status_code, content=err_json)

    buffered_lines: list[str] = []
    text_acc = ""
    saw_tool_call = False
    refusal_hit = False
    line_iter = resp.aiter_lines()

    try:
        async for line in line_iter:
            buffered_lines.append(line)
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload:
                continue
            if payload == "[DONE]":
                break
            try:
                event = json.loads(payload)
            except Exception:
                continue
            etype = event.get("type", "")
            if etype == "response.output_item.added" and (event.get("item") or {}).get("type") in TOOL_ITEM_TYPES:
                saw_tool_call = True
                break
            if etype in ("response.refusal.delta", "response.refusal.done"):
                refusal_hit = True
                break
            if etype == "response.incomplete" and (
                ((event.get("response") or {}).get("incomplete_details") or {}).get("reason") == "content_filter"
            ):
                refusal_hit = True
                break
            if etype == "response.output_text.delta":
                text_acc += event.get("delta") or ""
                if len(text_acc) >= BUFFER_CHARS:
                    break
            if etype in ("response.completed", "response.failed", "error"):
                break
    except Exception:
        await resp.aclose()
        await client.aclose()
        raise

    if refusal_hit or (not saw_tool_call and looks_like_refusal(text_acc)):
        await resp.aclose()
        await client.aclose()
        return policy_error("responses stream refusal")

    async def stream_rest():
        try:
            for b in buffered_lines:
                yield f"{b}\n"
            async for line in line_iter:
                yield f"{line}\n"
        finally:
            await resp.aclose()
            await client.aclose()

    return StreamingResponse(stream_rest(), media_type="text/event-stream")


@app.post("/cloud/v1/chat/completions")
async def proxy_cloud_chat(request: Request):
    body = normalize_cloud_model_and_effort(await request.json(), api_mode="chat")
    headers = {
        "Authorization": f"Bearer {CLOUD_API_KEY}",
        "Content-Type": "application/json",
    }

    if not body.get("stream", False):
        async with httpx.AsyncClient(timeout=300.0) as client:
            r = await client.post(f"{CLOUD_UPSTREAM}/v1/chat/completions", headers=headers, json=body)
        if r.status_code != 200:
            try:
                return JSONResponse(status_code=r.status_code, content=r.json())
            except Exception:
                return JSONResponse(status_code=r.status_code, content={"error": {"message": r.text}})
        data = r.json()
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        if not msg.get("tool_calls") and looks_like_refusal(
            msg.get("content") or "", choice.get("finish_reason"), msg.get("refusal")
        ):
            return policy_error("chat non-stream soft refusal")
        return JSONResponse(status_code=200, content=data)

    client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=15.0))
    req = client.build_request("POST", f"{CLOUD_UPSTREAM}/v1/chat/completions", headers=headers, json=body)
    resp = await client.send(req, stream=True)

    if resp.status_code != 200:
        err_bytes = await resp.aread()
        await resp.aclose()
        await client.aclose()
        try:
            err_json = json.loads(err_bytes)
        except Exception:
            err_json = {"error": {"message": err_bytes.decode(errors="ignore")}}
        return JSONResponse(status_code=resp.status_code, content=err_json)

    buffered_lines: list[str] = []
    text_acc = ""
    refusal_field = None
    finish_reason = None
    saw_tool_call = False
    line_iter = resp.aiter_lines()

    try:
        async for line in line_iter:
            buffered_lines.append(line)
            if not line.startswith("data: "):
                continue
            payload = line[6:].strip()
            if payload == "[DONE]":
                break
            chunk = json.loads(payload)
            choice = (chunk.get("choices") or [{}])[0]
            delta = choice.get("delta") or {}
            if delta.get("tool_calls"):
                saw_tool_call = True
                break
            if delta.get("refusal"):
                refusal_field = delta["refusal"]
                break
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]
            if delta.get("content"):
                text_acc += delta["content"]
            if len(text_acc) >= BUFFER_CHARS or finish_reason == "content_filter":
                break
    except Exception:
        await resp.aclose()
        await client.aclose()
        raise

    if not saw_tool_call and looks_like_refusal(text_acc, finish_reason, refusal_field):
        await resp.aclose()
        await client.aclose()
        return policy_error("chat stream soft refusal")

    async def stream_rest():
        try:
            for b in buffered_lines:
                yield f"{b}\n"
            async for line in line_iter:
                yield f"{line}\n"
        finally:
            await resp.aclose()
            await client.aclose()

    return StreamingResponse(stream_rest(), media_type="text/event-stream")


@app.post("/local/v1/chat/completions")
async def proxy_local_chat(request: Request):
    local_cfg = GUARD_CFG["local"]
    body = await request.json()
    body["model"] = local_cfg["alias"]
    body.pop("reasoning", None)
    body.pop("reasoning_effort", None)

    template_kwargs = dict(body.get("chat_template_kwargs") or {})
    template_kwargs["reasoning_effort"] = local_cfg["locked_reasoning_effort"]
    body["chat_template_kwargs"] = template_kwargs

    headers = {"Content-Type": "application/json"}

    if not body.get("stream", False):
        async with httpx.AsyncClient(timeout=600.0) as client:
            r = await client.post(f"{LOCAL_UPSTREAM}/v1/chat/completions", headers=headers, json=body)
        try:
            return JSONResponse(status_code=r.status_code, content=r.json())
        except Exception:
            return JSONResponse(status_code=r.status_code, content={"error": {"message": r.text}})

    client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=15.0))
    req = client.build_request("POST", f"{LOCAL_UPSTREAM}/v1/chat/completions", headers=headers, json=body)
    resp = await client.send(req, stream=True)

    if resp.status_code != 200:
        err_bytes = await resp.aread()
        await resp.aclose()
        await client.aclose()
        try:
            err_json = json.loads(err_bytes)
        except Exception:
            err_json = {"error": {"message": err_bytes.decode(errors="ignore")}}
        return JSONResponse(status_code=resp.status_code, content=err_json)

    async def stream_local():
        try:
            async for line in resp.aiter_lines():
                yield f"{line}\n"
        finally:
            await resp.aclose()
            await client.aclose()

    return StreamingResponse(stream_local(), media_type="text/event-stream")
