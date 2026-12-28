"""Named ports of this machine for a command in the sandbox, which has no network (run E3 with the FHIR servers).

    python ports.py outside DIR ADDRESS               on the machine: the services' loopback ports, as sockets in DIR
    python ports.py inside DIR COMMAND...             in the sandbox: the same ports on its own loopback address

Only the ports below. BACK goes the other way: the gateway sends the notifications of a prior authorization to
the check, which listens in the sandbox; ADDRESS is that of Docker's own bridge, not one that other machines reach."""

import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

SERVICES = (5433, 5434, 5435, 8090, 8092, 8093, 8095)
BACK = 8094


def pump(a: socket.socket, b: socket.socket) -> None:
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    try:
        b.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def join(client: socket.socket, connect) -> None:
    with client:
        try:
            server = connect()
        except OSError:
            return
        with server:
            other = threading.Thread(target=pump, args=(server, client), daemon=True)
            other.start()
            pump(client, server)
            other.join()


def forward(listener: socket.socket, connect) -> None:
    def accept():
        while True:
            threading.Thread(target=join, args=(listener.accept()[0], connect), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()


def at_port(port: int):
    def connect():
        s = socket.create_connection(("127.0.0.1", port), 10)
        s.settimeout(None)      # 10 seconds to connect, and none to be idle: a database's connection often is
        return s
    return connect


def at_path(path: Path):
    def connect():
        s = socket.socket(socket.AF_UNIX)
        s.connect(str(path))
        return s
    return connect


def on_path(path: Path) -> socket.socket:
    path.unlink(missing_ok=True)
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(path))
    path.chmod(0o600)
    s.listen(128)
    return s


def main() -> int:
    mode, directory = sys.argv[1], Path(sys.argv[2])
    if mode == "outside":
        for port in SERVICES:
            forward(on_path(directory / f"{port}.sock"), at_port(port))
        forward(socket.create_server((sys.argv[3], BACK), backlog=16), at_path(directory / "back.sock"))
        while True:
            time.sleep(3600)
    for port in SERVICES:
        forward(socket.create_server(("127.0.0.1", port), backlog=128), at_path(directory / f"{port}.sock"))
    forward(on_path(directory / "back.sock"), at_port(BACK))
    return subprocess.run(sys.argv[3:]).returncode


if __name__ == "__main__":
    sys.exit(main())
