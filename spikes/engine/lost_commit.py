"""What happens if the answer to a COMMIT of the catalog is lost (docs/phase-13-plan.md).

    python lost_commit.py CATALOG_PORT OUT.json          (PostgreSQL, empty and disposable, user/password/db: lakehouse)

DuckDB writes to a DuckLake catalog through a stand-in for the network, which cuts the connection at a chosen moment of a write:

    before   the COMMIT does not reach the database
    after    the database commits, and its answer does not come back

For each: what the writer is told, what a new connection finds, and what a second try does, blind or only after a look: each write
carries its own identifier in the snapshot's message. A write whose answer is lost can be in the catalog with its files gone, because
the writer took it for a failure and removed them; then the table is made again from the snapshot before it, which is whole."""

import json
import socket
import struct
import sys
import tempfile
import threading
import uuid
from pathlib import Path

import duckdb


class Cut:
    """Passes everything on until it is armed; then acts once, at the first COMMIT."""
    def __init__(self, target: int):
        self.target, self.armed, self.fired = target, None, 0
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            client = self.listener.accept()[0]
            server = socket.create_connection(("127.0.0.1", self.target))
            state = {"mute": False}
            threading.Thread(target=self.up, args=(client, server, state), daemon=True).start()
            threading.Thread(target=self.down, args=(client, server, state), daemon=True).start()

    @staticmethod
    def drop(*sockets):
        for s in sockets:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def up(self, client, server, state):
        # Whole messages: a COMMIT is only looked for in a query ('Q'), as the end of its text.
        buffer, started = b"", False
        try:
            while data := client.recv(65536):
                buffer += data
                while True:
                    head = 0 if not started else 1
                    if len(buffer) < head + 4:
                        break
                    size = head + struct.unpack("!I", buffer[head:head + 4])[0]
                    if len(buffer) < size:
                        break
                    message, buffer = buffer[:size], buffer[size:]
                    if not started:
                        started = True
                    elif self.armed and message[:1] == b"Q" and message[5:].rstrip(b"\0; \n").upper().endswith(b"COMMIT"):
                        how, self.armed = self.armed, None
                        self.fired += 1
                        if how == "before":
                            return
                        state["mute"] = True
                    server.sendall(message)
        except OSError:
            pass
        finally:
            self.drop(client, server)

    def down(self, client, server, state):
        try:
            while data := server.recv(65536):
                if state["mute"]:
                    if b"COMMIT\0" in data:     # the database has committed: this is the answer that is lost
                        return
                    continue
                client.sendall(data)
        except OSError:
            pass
        finally:
            self.drop(client, server)


def connect(port: int, data: Path):
    con = duckdb.connect(config={"threads": 2})
    for e in ("ducklake", "postgres"):
        con.execute(f"LOAD {e}")
    version = ", DUCKLAKE_VERSION '1.0'" if int(duckdb.__version__.split(".")[0]) >= 2 else ""
    con.execute(f"ATTACH 'ducklake:postgres:host=127.0.0.1 port={port} dbname=lakehouse user=lakehouse password=lakehouse sslmode=disable' AS lh (DATA_PATH '{data}/'{version})")
    con.execute("USE lh")
    return con


def write(con, value: int, key: str) -> str | None:
    """One batch, with its key in the snapshot. The error, if there was one."""
    try:
        con.execute("BEGIN")
        con.execute(f"INSERT INTO t SELECT {value}, i FROM range(1000) r(i)")
        con.execute(f"CALL lh.set_commit_message('writer', '{key}')")
        con.execute("COMMIT")
    except duckdb.Error as e:
        return f"{type(e).__name__}: {str(e).splitlines()[0][:160]}"
    return None


def main() -> int:
    target, out = int(sys.argv[1]), {"duckdb": duckdb.__version__, "cases": {}}
    data = Path(tempfile.mkdtemp())
    direct = lambda: connect(target, data)  # noqa: E731
    con = direct()
    con.execute("CREATE TABLE t (batch INTEGER, i BIGINT)")
    con.close()

    def rows(v):
        try:
            return direct().execute(f"SELECT count(*) FROM t WHERE batch = {v}").fetchall()[0][0]
        except duckdb.Error as e:
            return f"unreadable: {str(e).splitlines()[0].replace(str(data), 'DATA')[:90]}"

    def before_it(v, key):
        """The table as it was in the snapshot before the one with this key."""
        con = direct()
        last = con.execute(f"SELECT min(snapshot_id) - 1 FROM lh.snapshots() WHERE commit_message = '{key}'").fetchall()[0][0]
        con.execute(f"CREATE OR REPLACE TABLE t AS SELECT * FROM t AT (VERSION => {last})")
        con.close()
    known = lambda key: direct().execute(f"SELECT count(*) FROM lh.snapshots() WHERE commit_message = '{key}'").fetchall()[0][0]  # noqa: E731
    cut = Cut(target)
    for n, how in enumerate(("before", "after", "before", "after"), 1):
        writer, key = connect(cut.port, data), str(uuid.uuid4())
        cut.armed = how
        case = {"cut": how, "told": write(writer, n, key)}
        case["fired"], cut.armed = cut.fired == n, None
        case["rows_found"], case["key_found"] = rows(n), known(key)
        try:
            case["same_connection_works"] = writer.execute("SELECT 1 FROM t LIMIT 1").fetchall() is not None
        except duckdb.Error as e:
            case["same_connection_works"] = f"{type(e).__name__}"
        if n <= 2:
            case["retry"] = "blind"
            case["retry_error"] = write(direct(), n, str(uuid.uuid4()))
            case["rows_after_retry"] = rows(n)
        # The look: the catalog says whether the write is there, and a read of all of it whether it can be used.
        if known(key) and rows(n) != 1000:
            before_it(n, key)
            case["recovered"] = "the snapshot before it, and the write again"
            case["retry_error"] = write(direct(), n, str(uuid.uuid4()))
        elif not rows(n):
            case["recovered"] = "the write again"
            case["retry_error"] = write(direct(), n, key)
        case["rows_in_the_end"] = {v: rows(v) for v in range(1, n + 1)}
        out["cases"][str(n)] = case
    Path(sys.argv[2]).write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))
    c = out["cases"]
    expected = all(x["fired"] for x in c.values()) and all(v == 1000 for v in c["4"]["rows_in_the_end"].values())
    return 0 if expected else 1


if __name__ == "__main__":
    sys.exit(main())
