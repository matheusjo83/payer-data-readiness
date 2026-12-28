"""The only way out for a command of run.py that prepares dependencies: named hosts, HTTPS only.

    python allow_proxy.py outside SOCKET LOG HOST...     on the machine: a proxy on a Unix socket
    python allow_proxy.py inside SOCKET COMMAND...       in the sandbox: 127.0.0.1:3128 to that socket

It accepts CONNECT to port 443 of the hosts given, and writes every request, allowed or not, to LOG."""

import os
import socket
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path


def pump(a: socket.socket, b: socket.socket) -> None:
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    for s in (a, b):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def join(a: socket.socket, b: socket.socket) -> None:
    other = threading.Thread(target=pump, args=(a, b), daemon=True)
    other.start()
    pump(b, a)
    other.join()
    a.close()
    b.close()


def handle(client: socket.socket, hosts: set[str], log) -> None:
    head = b""
    while b"\r\n\r\n" not in head and len(head) < 65536:
        data = client.recv(4096)
        if not data:
            break
        head += data
    words = head.split(b"\r\n")[0].decode("ascii", "replace").split()
    target = words[1] if len(words) == 3 else ""
    host, _, port = target.rpartition(":")
    allowed = bool(words) and words[0] == "CONNECT" and port == "443" and host in hosts
    log.write(f"{datetime.now(timezone.utc):%FT%TZ} {'allowed' if allowed else 'refused'} {' '.join(words[:2])[:200]}\n")
    log.flush()
    if not allowed:
        client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        client.close()
        return
    try:
        server = socket.create_connection((host, 443), 30)
    except OSError:
        client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
        client.close()
        return
    server.settimeout(None)
    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
    join(client, server)


def serve(listener: socket.socket, one) -> None:
    listener.listen(128)
    while True:
        connection, _ = listener.accept()
        threading.Thread(target=one, args=(connection,), daemon=True).start()


def main() -> int:
    mode, path = sys.argv[1:3]
    if mode == "outside":
        Path(path).unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(path)
        os.chmod(path, 0o600)
        with open(sys.argv[3], "a") as log:
            serve(listener, lambda c: handle(c, set(sys.argv[4:]), log))
    listener = socket.create_server(("127.0.0.1", 3128))

    def forward(client):
        outside = socket.socket(socket.AF_UNIX)
        outside.connect(path)
        join(client, outside)
    threading.Thread(target=serve, args=(listener, forward), daemon=True).start()
    return subprocess.run(sys.argv[3:]).returncode


if __name__ == "__main__":
    sys.exit(main())
