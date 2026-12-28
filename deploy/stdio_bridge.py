"""Fixed SSH command. Forward raw MCP stdio to the socket-activated service."""

import os
import socket
import stat
import sys
import threading
from contextlib import suppress

SOCKET_PATH = "/run/everything-mcp.sock"
CHUNK = 65536
EOF_GRACE = 120


def bridge(peer, stdin_fd, stdout):
    finished = threading.Event()

    def stop():
        with suppress(OSError):
            peer.shutdown(socket.SHUT_RDWR)

    def upload():
        try:
            while not finished.is_set():
                data = os.read(stdin_fd, CHUNK)
                if not data:
                    # Let the worker finish outstanding replies after the SSH input closes.
                    peer.shutdown(socket.SHUT_WR)
                    if not finished.wait(EOF_GRACE):
                        stop()
                    return
                peer.sendall(data)
        except OSError:
            stop()

    # A peer can disconnect while stdin is still open. Use unbuffered os.read
    # so a blocked daemon cannot hold Python's stdin lock during process exit.
    threading.Thread(target=upload, daemon=True).start()
    try:
        while data := peer.recv(CHUNK):
            stdout.write(data)
            stdout.flush()
    finally:
        finished.set()
        stop()


def main():
    try:
        if os.getenv("SSH_ORIGINAL_COMMAND") == "ha-probe":
            if stat.S_ISSOCK(os.stat(SOCKET_PATH).st_mode) and os.access(SOCKET_PATH, os.W_OK):
                print("everything-mcp-ready")
                return 0
            return 1
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.connect(SOCKET_PATH)
            bridge(peer, sys.stdin.fileno(), sys.stdout.buffer)
    except OSError:
        # Never mix diagnostics, SSH arguments or exception details into MCP.
        print("Everything MCP connection closed or unavailable.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
