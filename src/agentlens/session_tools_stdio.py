"""Run by a session's program (Codex, say) as an MCP server: passes lines between it and the agentlens that runs the
session, which answers them (agentlens.session_tools). It ends with either of them.

It's run by its path, isolated, so it imports nothing but Python's own, and starts at once.
"""

import json
import os
import socket
import sys
import threading

PORT, TOKEN = "AGENTLENS_SESSION_PORT", "AGENTLENS_SESSION_TOKEN"
ROLE = "session"  # in the link's auth (agentlens.link)
STOP = "stop"  # and that of what asks before each tool call (agentlens.engines.codex_stop)
LAST_SECONDS = 2.0  # for answers still on their way once the program closes its end


def main() -> int:
    try:
        sock = socket.create_connection(("127.0.0.1", int(os.environ[PORT])), timeout=10)
        sock.settimeout(None)
        sock.sendall((json.dumps({"type": "auth", "role": ROLE, "token": os.environ[TOKEN]}) + "\n").encode())
    except (KeyError, ValueError, OSError) as e:
        print(f"agentlens isn't there to answer: {e}", file=sys.stderr)
        return 1

    def answers() -> None:
        try:
            for raw in sock.makefile("rb"):
                sys.stdout.buffer.write(raw)
                sys.stdout.buffer.flush()
        except (OSError, ValueError):
            pass
        os._exit(0)  # agentlens has gone, or closed the session: the other thread may wait on stdin for ever

    reading = threading.Thread(target=answers, daemon=True)
    reading.start()
    try:
        for raw in sys.stdin.buffer:
            sock.sendall(raw)
        sock.shutdown(socket.SHUT_WR)
    except OSError:
        pass
    reading.join(LAST_SECONDS)
    return 0


if __name__ == "__main__":
    sys.stdout.flush()
    os._exit(main())
