"""Stands in for a Codex agentlens leaves running (`codex app-server --listen ws://…`), for codex_background's tests: one
WebSocket connection at a time each on a thread, the token's hash checked, and one session. What it's told goes in `log`.

    python codex_left.py LOG app-server --listen ws://127.0.0.1:PORT --ws-auth capability-token --ws-token-sha256 HASH

"wait" in the instruction: its turn waits on an approval. "refuse": thread/resume is refused.
"""

import hashlib
import json
import socket
import struct
import sys
import threading
import time

log, args = sys.argv[1], sys.argv[2:]
port = int(args[args.index("--listen") + 1].rsplit(":", 1)[1])
wanted = args[args.index("--ws-token-sha256") + 1]
state = {"flags": None, "at": time.time(), "turn": "completed"}


def serve(conn: socket.socket) -> None:
    said = conn.makefile("rb")
    head = []
    while line := said.readline().strip():
        head.append(line.decode())
    token = next((h.split()[-1] for h in head if h.startswith("Authorization:")), "")
    if hashlib.sha256(token.encode()).hexdigest() != wanted:
        conn.sendall(b"HTTP/1.1 401 Unauthorized\r\n\r\n")
        conn.close()
        return
    conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")

    def tell(data: bytes, kind: int = 1, last: bool = True) -> None:
        size = len(data)
        conn.sendall(bytes([(0x80 if last else 0) | kind]) + (
            bytes([size]) if size < 126 else b"\x7e" + struct.pack(">H", size) if size < 65536 else
            b"\x7f" + struct.pack(">Q", size)) + data)

    while True:
        first = said.read(2)
        if len(first) < 2:
            return
        size = first[1] & 127
        if size == 126:
            size = struct.unpack(">H", said.read(2))[0]
        elif size == 127:
            size = struct.unpack(">Q", said.read(8))[0]
        mask = said.read(4)
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(said.read(size)))
        if first[0] & 15 == 10:
            continue
        message = json.loads(data)
        with open(log, "a", encoding="utf-8") as out:
            out.write(json.dumps(message) + "\n")
        if "id" not in message:
            continue
        method, params, result = message["method"], message.get("params") or {}, {}
        if method == "turn/start":
            text = params["input"][0]["text"]
            state.update(turn="inProgress", at=time.time(), flags=["waitingOnApproval"] if "wait" in text else [])
        elif method == "turn/interrupt":
            state.update(turn="interrupted", flags=None)
        elif method == "thread/read":
            on = state["flags"] is not None
            result = {"thread": {"id": params["threadId"], "updatedAt": state["at"], "status": {
                "type": "active", "activeFlags": state["flags"]} if on else {"type": "idle"}}}
        elif method == "thread/turns/list":
            result = {"data": [{"id": "turn-1", "status": state["turn"]}]}
        elif method == "echo":
            result = params
        elif method == "test/done":
            state.update(turn="completed", flags=None, at=params["at"])
        answer = {"id": message["id"], "result": result}
        if method == "thread/resume" and "refuse" in params["cwd"]:
            answer = {"id": message["id"], "error": {"message": "already has an active writer"}}
        tell(b"ping", 9)
        tell(json.dumps({"method": "thread/status/changed", "params": {}}).encode())
        whole = json.dumps(answer).encode()
        tell(whole[:5], 1, last=False)  # in two frames, as a long one may come
        tell(whole[5:], 0)


server = socket.create_server(("127.0.0.1", port))
while True:
    threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()
