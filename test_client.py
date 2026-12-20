"""Minimal MCP stdio client to test server.py like Claude Code does.
Usage: python test_client.py <tool> '<json args>'   |   python test_client.py --list"""
import json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
# same interpreter as .mcp.json (venv outside synced folders), else the one running this script
PY = os.environ.get("BAMBU_MCP_PY") or next(
    (p for p in [os.path.expanduser(r"~\.venvs\bambu-lab\Scripts\python.exe")] if os.path.exists(p)), sys.executable)


def session(calls):
    p = subprocess.Popen([PY, "-I", os.path.join(HERE, "server.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    def send(m):
        p.stdin.write((json.dumps(m) + "\n").encode()); p.stdin.flush()
    def recv():
        return json.loads(p.stdout.readline().decode("utf-8"))
    send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
          "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}})
    init = recv()
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    out = [init]
    for i, (name, args) in enumerate(calls, start=2):
        if name == "--list":
            send({"jsonrpc": "2.0", "id": i, "method": "tools/list"})
        else:
            send({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}})
        out.append(recv())
    p.stdin.close(); p.wait(timeout=30)
    return out


if __name__ == "__main__":
    if sys.argv[1] == "--list":
        res = session([("--list", None)])
        print("server:", res[0]["result"]["serverInfo"], "| instructions:", len(res[0]["result"]["instructions"]), "chars")
        for t in res[1]["result"]["tools"]:
            print(f"- {t['name']}: {t['description'][:90]}")
    else:
        res = session([(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv) > 2 else {})])
        r = res[1]
        if "error" in r:
            print("RPC ERROR", r["error"]); sys.exit(1)
        for c in r["result"]["content"]:
            if c["type"] == "text":
                print(c["text"][:int(os.environ.get("MAXCHARS", "6000"))])
            else:
                print(f"[{c['type']} {c.get('mimeType')} {len(c.get('data', ''))} b64 chars]")
        print("isError:", r["result"]["isError"])
