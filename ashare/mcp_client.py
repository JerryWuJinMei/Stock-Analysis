"""通达信远程 MCP 客户端（纯标准库，无第三方依赖）。"""
import os, json, urllib.request, itertools, threading

URL = os.environ.get("TDX_MCP_URL", "https://txmcp.tdx.com.cn:3001/traemcp")
TOKEN = os.environ.get("TDX_AUTH_TOKEN", "")

_lock = threading.Lock()
_id = itertools.count(1)
_local = threading.local()


def _sid():
    return getattr(_local, "sid", None)


def _parse_sse(text):
    out = []
    for block in text.split("\n\n"):
        data = [l[5:].lstrip() for l in block.splitlines() if l.startswith("data:")]
        if data:
            try:
                out.append(json.loads("\n".join(data)))
            except Exception:
                pass
    return out

def _post(payload, timeout):
    headers = {"Content-Type": "application/json",
               "Accept": "application/json, text/event-stream",
               "Authorization": "Bearer " + TOKEN}
    if _sid():
        headers["Mcp-Session-Id"] = _sid()
    req = urllib.request.Request(URL, data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode()
        ctype = r.headers.get("content-type", "")
        sid = r.headers.get("mcp-session-id")
    if sid:
        _local.sid = sid
    if not body.strip():
        return [], 202
    return (_parse_sse(body) if "event-stream" in ctype else [json.loads(body)]), 200

def _ensure_session():
    if _sid():
        return
    _post({"jsonrpc": "2.0", "id": next(_id), "method": "initialize",
           "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                      "clientInfo": {"name": "ashare-scan", "version": "1.0"}}}, 30)
    _post({"jsonrpc": "2.0", "method": "notifications/initialized"}, 10)

def rpc(method, params=None, timeout=90):
    _ensure_session()
    with _lock:
        rid = next(_id)
    payload = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        payload["params"] = params
    msgs, _ = _post(payload, timeout)
    for m in msgs:
        if m.get("id") == rid:
            if "error" in m:
                raise RuntimeError(m["error"])
            return m.get("result")
    raise RuntimeError("no response for id=%s" % rid)

def list_tools():
    return rpc("tools/list")

def call(name, args, timeout=120):
    res = rpc("tools/call", {"name": name, "arguments": args}, timeout=timeout)
    text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
    low = text.lower()
    if text.startswith("MCP error") or "quota" in low or "quota has been reached" in low:
        raise RuntimeError(text.strip()[:200])
    return text

if __name__ == "__main__":
    ts = list_tools()["tools"]
    print(len(ts), "tools")
    for t in ts:
        print("-", t["name"], "|", (t.get("description") or "").splitlines()[0][:60])
