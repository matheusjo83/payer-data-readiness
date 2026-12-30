"""The only way out of the HL7 validator: questions about codes, to tx.fhir.org and to nothing else (item 13.4).

    python scripts/tx_proxy.py serve DIR               on the machine: listens on DIR/tx.sock, writes DIR/requests.jsonl
    python scripts/tx_proxy.py start DIR               the same in the background, on a runner limited to the server's addresses
    python scripts/tx_proxy.py check DIR               asks one known code and one that does not exist, through the socket
    python -I tx_proxy.py relay SOCKET COMMAND...      in the validator's container, which has no network: 127.0.0.1:8080 to the socket

It is not a general proxy: the server is a constant, and no request can name another. A request is not passed on, it is
written again from what the lists below allow, so what they do not know does not leave: an operation, a parameter or a
resource that is not of terminology is refused, and headers, narratives and the free text of a concept are left out. A
redirect is not followed. TLS certificates are checked. There are no credentials to send, and none is accepted.

requests.jsonl says, for each request, the operation, how it ended and, by code system, how many codes were asked and what
came back; never the codes. An answer that did not come is `unavailable`: coverage() counts it, and fhir/validate.py fails
the validation for it. It is never a code that was checked."""

import http.client
import http.server
import json
import os
import random
import re
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

HOST = "tx.fhir.org"
BASE = "/r4"
SERVER = f"https://{HOST}"                 # what the reports name
LOCAL = f"http://127.0.0.1:8080{BASE}"     # what the validator is given
MOST_REQUEST, MOST_ANSWER = 32 * 2**20, 64 * 2**20
# A question is asked again a few times, with waits that grow and vary, and never for longer than LONGEST. Without an answer after
# that it is `unavailable`, which fails the validation: nothing is taken as checked.
SECONDS, WAITS, LONGEST = 60, (1, 4, 10), 120
AGENT = "fhir-validator"

# What may follow each operation: names, and the form of their values. A definition is looked for by its canonical URL.
CANONICAL = re.compile(r"(https?://|urn:oid:)[^\s?#]{1,300}")
WORD = re.compile(r"[\w.-]{1,100}")
EITHER = re.compile(f"{CANONICAL.pattern}|{WORD.pattern}")      # a version may come with its system: system|version
FIND = {"url": CANONICAL, "version": WORD, "_summary": WORD, "_elements": re.compile(r"[\w,.-]{1,200}"), "_count": re.compile(r"\d{1,4}"), "_format": re.compile(r"json|application/fhir\+json")}
GETS = {f"{BASE}/metadata": {"mode": re.compile("terminology"), "_summary": re.compile("true")}, f"{BASE}/ValueSet": FIND, f"{BASE}/CodeSystem": FIND}
CACHE = f"{BASE}/$cache-control"
POSTS = {f"{BASE}/{o}" for o in ("CodeSystem/$validate-code", "ValueSet/$validate-code", "CodeSystem/$batch-validate-code",
                                 "ValueSet/$batch-validate-code", "ValueSet/$expand", "CodeSystem/$subsumes", "$cache-control")} | {BASE}
# Parameters of those operations with a simple value, and those with a structure of terminology.
SIMPLE = {"url", "valueSetVersion", "version", "system", "systemVersion", "code", "display", "displayLanguage", "cache-id", "mode", "diagnostics",
          "lenient-display-validation", "valueset-membership-only", "default-to-latest-version", "inferSystem", "abstract", "profile",
          "system-version", "force-system-version", "check-system-version", "default-system-version", "default-valueset-version",
          "check-valueset-version", "force-valueset-version", "includeDefinition", "excludeNested", "activeOnly", "limitedExpansion",
          "incomplete-ok", "count", "offset", "exclude-system", "useSupplement", "includeDesignations", "hierarchical", "heirarchical",
          "profile-url", "sealed"}
# The validator asks this way when every value is a simple one: the same names as in SIMPLE, and no others. A value set of its own
# making, which the server has from an earlier question, is named by a UUID.
ONE = {**dict.fromkeys(SIMPLE, EITHER), "url": re.compile(f"{CANONICAL.pattern}|urn:uuid:[0-9a-f-]{{36}}"), "system": CANONICAL,
       "code": re.compile(r"[\x21-\x7e][\x20-\x7e]{0,99}"), "display": re.compile(r"[^\x00-\x1f\x7f]{1,300}")}
GETS |= {f"{BASE}/{kind}/$validate-code": ONE for kind in ("ValueSet", "CodeSystem")}
CODINGS = {"coding": "valueCoding", "codingA": "valueCoding", "codingB": "valueCoding", "codeableConcept": "valueCodeableConcept"}
RESOURCES = {"valueSet": {"ValueSet"}, "tx-resource": {"ValueSet", "CodeSystem"}, "validation": {"Parameters"}, "profile": {"Parameters"},
             "expansion": {"Parameters"}}
VALUES = {"valueUri": str, "valueUrl": str, "valueCanonical": str, "valueCode": str, "valueString": str, "valueId": str,
          "valueBoolean": bool, "valueInteger": int, "valueDateTime": str}
LEFT_OUT = {"text", "contact", "meta"}      # of a value set or code system: nothing an answer needs
SYSTEM = re.compile(r"(https?://|urn:(oid|uuid|iso|ietf):)\S{1,300}")
HEADERS = ("x-cache-id", "cache-id")        # the server's session, which the validator sends back


class Refused(Exception):
    pass


def simple(value, kind: type = str):
    if type(value) is not kind or (kind is str and (len(value) > 1000 or not value.isprintable())):
        raise Refused("a value of another kind, too long or with control characters")
    return value


def coding(c: dict) -> dict:
    if not isinstance(c, dict) or c.keys() - {"system", "version", "code", "display", "userSelected"}:
        raise Refused("a coding with something else")
    if "system" in c and not SYSTEM.fullmatch(simple(c["system"])):
        raise Refused("a code system that is not a URI")
    return {k: simple(v) for k, v in c.items() if k != "userSelected"}


def terminology(node, top: bool = True):
    """A value set or a code system as it is, without narrative. Another resource inside it is refused."""
    if isinstance(node, dict):
        if not top and ("resourceType" in node or "contained" in node):
            raise Refused("a resource inside another")
        return {k: terminology(v, False) for k, v in node.items() if not (top and k in LEFT_OUT)}
    return [terminology(v, False) for v in node] if isinstance(node, list) else node


def parameters(body: dict) -> dict:
    if body.keys() - {"resourceType", "parameter", "id"}:
        raise Refused("Parameters with something else")
    out = []
    for p in body.get("parameter", []):
        name = p.get("name")
        rest = {k: v for k, v in p.items() if k != "name"}
        if len(rest) != 1:
            raise Refused(f"the parameter {str(name)[:40]!r} has not one value")
        (field, value), = rest.items()
        if field == "resource" and name in RESOURCES and isinstance(value, dict) and value.get("resourceType") in RESOURCES[name]:
            value = parameters(value) if value["resourceType"] == "Parameters" else terminology(value)
        elif CODINGS.get(name) == field:
            if field == "valueCoding":
                value = coding(value)
            elif isinstance(value, dict) and not value.keys() - {"coding", "text"}:
                value = {"coding": [coding(c) for c in value.get("coding", [])]}
            else:
                raise Refused("a concept with something else")
        elif name in SIMPLE and field in VALUES:
            value = simple(value, VALUES[field])
        else:
            raise Refused(f"the parameter {str(name)[:40]!r} with {str(field)[:40]}")
        out.append({"name": name, field: value})
    return {"resourceType": "Parameters", "parameter": out}


def rewritten(path: str, body: bytes) -> dict:
    """The body to send, made of what is allowed in this one."""
    try:
        said = json.loads(body)
        kind = said.get("resourceType")
        if path != BASE:
            if kind != "Parameters":
                raise Refused(f"a {str(kind)[:40]}, not Parameters")
            return parameters(said)
        if kind != "Bundle" or said.get("type") != "batch":
            raise Refused("not a batch")
        entries = []
        for e in said.get("entry", []):
            url = e["request"]["url"].lstrip("/")
            if e["request"]["method"] != "POST" or f"{BASE}/{url}" not in POSTS or e["resource"].get("resourceType") != "Parameters":
                raise Refused("a batch with another operation")
            entries.append({"resource": parameters(e["resource"]), "request": {"method": "POST", "url": url}})
        return {"resourceType": "Bundle", "type": "batch", "entry": entries}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise Refused(f"not readable as a question about codes ({type(e).__name__})") from None


def query(path: str, text: str, allowed: dict) -> str:
    """The query to send. Every name and value has to be allowed; a search has to say which definition it wants."""
    said = parse_qsl(text, keep_blank_values=True)
    for name, value in said:
        if name not in allowed or not allowed[name].fullmatch(value):
            raise Refused(f"the query's {name[:40]!r}")
    if allowed is FIND and "url" not in dict(said):
        raise Refused("a search without the URL of a definition")
    return f"{path}?{urlencode(said)}" if said else path


def asked(node) -> list[str]:
    """The code system of each code in a question; "" where the question leaves it to the server."""
    if isinstance(node, list):
        return [s for v in node for s in asked(v)]
    if not isinstance(node, dict):
        return []
    if node.get("resourceType") == "Bundle":
        return asked([e.get("resource") for e in node.get("entry", [])])
    if node.get("resourceType") != "Parameters":
        return []
    by_name = {p.get("name"): p for p in node.get("parameter", [])}
    if inner := [p["resource"] for p in node["parameter"] if p.get("name") == "validation"]:
        return asked(inner)
    if "coding" in by_name:
        return [by_name["coding"]["valueCoding"].get("system", "")]
    if "codeableConcept" in by_name:
        return [c.get("system", "") for c in by_name["codeableConcept"]["valueCodeableConcept"]["coding"]]
    if "code" in by_name:
        # In a question to a code system, `url` is that system's. In one to a value set, it is the value set's.
        url = by_name.get("url", {})
        said = by_name.get("system") or ({} if "valueSet" in by_name or "inferSystem" in by_name or "/ValueSet/" in str(url) else url)
        return [next((v for k, v in said.items() if k != "name"), "")]
    return []


def results(node) -> list[str]:
    """What came back for each question: valid, invalid, not_in_fragment, system_not_there or error."""
    if not isinstance(node, dict):
        return ["error"]
    if node.get("resourceType") == "Bundle":
        return [r for e in node.get("entry", []) for r in results(e.get("resource"))]
    if node.get("resourceType") != "Parameters":
        return ["error"]
    if inner := [p.get("resource") for p in node.get("parameter", []) if p.get("name") == "validation"]:
        return [r for i in inner for r in results(i)]
    said = {p.get("name"): p for p in node.get("parameter", [])}
    if "result" not in said:
        return ["error"]
    if said["result"].get("valueBoolean") is True:
        # Of a licensed system the server may have only a part. Of a code that is not in it, it says "true" and warns: not checked.
        issues = ((said.get("issues") or {}).get("resource") or {}).get("issue", [])
        return ["not_in_fragment" if any(i.get("code") == "code-invalid" for i in issues) else "valid"]
    # The server says when it does not have the code system: that code was not checked.
    return ["system_not_there" if said.keys() & {"x-caused-by-unknown-system", "x-unknown-system"} else "invalid"]


class Upstream(threading.local):
    """One connection for each connection of the validator. No proxy of the environment, no redirects."""
    connection = None

    def ask(self, method: str, target: str, body: bytes | None, headers: dict) -> tuple[int, dict, bytes]:
        if self.connection is None:
            self.connection = http.client.HTTPSConnection(HOST, 443, timeout=SECONDS, context=ssl.create_default_context())
        try:
            self.connection.request(method, target, body, headers)
            r = self.connection.getresponse()
            data = r.read(MOST_ANSWER + 1)
            if len(data) > MOST_ANSWER:
                raise http.client.HTTPException("an answer that is too large")
            return r.status, {k.lower(): v for k, v in r.getheaders()}, data
        except (OSError, http.client.HTTPException):
            self.connection.close()
            self.connection = None
            raise


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "tx-proxy", ""
    upstream, lock, waits, longest, log, taken = Upstream(), threading.Lock(), WAITS, LONGEST, None, False

    def address_string(self):
        return "validator"

    def log_message(self, *_):
        pass

    def record(self, operation: str, outcome: str, **more) -> None:
        with self.lock, open(self.log, "a") as f:
            f.write(json.dumps({"time": time.strftime("%FT%TZ", time.gmtime()), "operation": operation, "outcome": outcome, **more}) + "\n")

    def answer(self, status: int, body: bytes, headers: dict | None = None) -> None:
        self.send_response(status)
        for k, v in {"Content-Type": "application/fhir+json", **(headers or {})}.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def say(self, status: int, text: str) -> None:
        self.answer(status, json.dumps({"resourceType": "OperationOutcome", "issue": [
            {"severity": "error", "code": "processing", "diagnostics": text}]}).encode())

    def refuse(self, operation: str, why: str) -> None:
        self.close_connection = True
        # The body is taken and dropped first: a connection closed with part of it unread may lose the answer.
        length = self.headers.get("Content-Length", "")
        if not self.taken and length.isdigit() and int(length) <= MOST_REQUEST:
            self.rfile.read(int(length))
        self.record(operation, "refused", why=why)
        self.say(403, f"Refused by the terminology proxy: {why}")

    def pass_on(self, method: str, target: str, body: dict | None, question: dict | None = None) -> None:
        question = question or body
        operation = f"{method} {target.partition('?')[0].removeprefix(BASE).lstrip('/') or 'batch'}"
        headers = {"Host": HOST, "User-Agent": AGENT, "Accept": "application/fhir+json",
                   **({"Content-Type": "application/fhir+json"} if body is not None else {}),
                   **{h: v for h in HEADERS if (v := self.headers.get(h)) and re.fullmatch(r"[\w.-]{1,100}", v)}}
        data = json.dumps(body).encode() if body is not None else None
        started, why, since = time.monotonic(), None, round(time.time(), 3)
        for wait in (*self.waits, None):
            try:
                status, said, answer = self.upstream.ask(method, target, data, headers)
                if status not in (429, 502, 503, 504):
                    break
                why = f"status {status}"
            except (OSError, http.client.HTTPException) as e:
                why = type(e).__name__
            wait = None if wait is None else wait * random.uniform(1, 1.5)
            if wait is None or time.monotonic() - started + wait > self.longest:
                self.record(operation, "unavailable", why=why, codes=len(asked(question)), asked=since)
                return self.say(503, "The terminology server is not available")
            time.sleep(wait)
        ms = round(1000 * (time.monotonic() - started))
        if 300 <= status < 400:
            self.record(operation, "unavailable", why="a redirect, which is not followed", codes=len(asked(question)), asked=since)
            return self.say(502, "The terminology server answered with a redirect")
        systems = asked(question)
        try:
            got = results(json.loads(answer)) if systems else []
        except ValueError:
            got = ["error"]
        # A concept with several codes has one answer: it counts for each of them.
        got = got if len(got) == len(systems) else got[:1] * len(systems) if len(got) == 1 else ["error"] * len(systems)
        by_system: dict = {}
        for s, r in zip(systems, got):
            by_system.setdefault(s, Counter())[r] += 1
        self.record(operation, "answered", status=status, ms=ms, systems=by_system, asked=since)
        self.answer(status, answer, {k: v for k, v in said.items() if k in (*HEADERS, "content-type")})

    def do_GET(self) -> None:
        path, _, text = self.path.partition("?")
        if path not in GETS:
            return self.refuse(f"GET {path[:80]}", "not an operation of the list")
        try:
            target = query(path, text, GETS[path])
        except Refused as e:
            return self.refuse(f"GET {path}", str(e))
        self.pass_on("GET", target, None, {"resourceType": "Parameters", "parameter": [
            {"name": n, "valueString": v} for n, v in parse_qsl(text)]} if GETS[path] is ONE else None)

    def do_POST(self) -> None:
        self.taken = False      # one connection carries many questions
        path, _, text = self.path.partition("?")
        if path not in POSTS:
            return self.refuse(f"POST {path[:80]}", "not an operation of the list")
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MOST_REQUEST or self.headers.get("Content-Encoding"):
            return self.refuse(f"POST {path}", "no length, too long or encoded")
        try:
            target = query(path, text, {"mode": WORD, "cache-id": WORD} if path == CACHE else {})
            data, self.taken = self.rfile.read(int(length)), True
            body = {"resourceType": "Parameters"} if path == CACHE and not data else rewritten(path, data)
        except Refused as e:
            return self.refuse(f"POST {path}", str(e))
        self.pass_on("POST", target, body)

    def other(self) -> None:
        self.refuse(f"{self.command[:10]} {self.path[:80]}", "not an operation of the list")
    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_CONNECT = do_TRACE = other


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 64


def serve(directory: Path) -> Server:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "tx.sock"
    path.unlink(missing_ok=True)
    handler = type("Logged", (Handler,), {"log": directory / "requests.jsonl"})
    handler.log.touch()
    server = Server(str(path), handler)
    path.chmod(0o600)
    return server


def lines(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []


def coverage(requests: list[dict]) -> dict:
    """What was asked and what was not answered. `complete` only if something was asked and everything was answered."""
    outcomes = Counter(r["outcome"] for r in requests)
    systems: dict = {}
    for r in requests:
        for s, c in (r.get("systems") or {}).items():
            systems.setdefault(s or "(left to the server)", Counter()).update(c)
    return {"requests": len(requests), "answered": outcomes["answered"], "unavailable": outcomes["unavailable"], "refused": outcomes["refused"],
            "server_errors": sum(r.get("status", 0) >= 500 for r in requests),
            "why": dict(Counter(f"{r['operation']}: {r['why']}" for r in requests if r.get("why"))),
            "codes_by_system": {s: dict(sorted(c.items())) for s, c in sorted(systems.items())},
            "complete": bool(systems) and not outcomes["unavailable"] and not outcomes["refused"]
            and not any(r.get("status", 0) >= 500 for r in requests)}


class Local(http.client.HTTPConnection):
    def __init__(self, path: Path):
        super().__init__("127.0.0.1", timeout=200)
        self.at = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.at))


def ask(directory: Path, system: str, code: str) -> str:
    connection = Local(directory / "tx.sock")
    connection.request("POST", f"{BASE}/CodeSystem/$validate-code", json.dumps({"resourceType": "Parameters", "parameter": [
        {"name": "url", "valueUri": system}, {"name": "code", "valueCode": code}]}), {"Content-Type": "application/fhir+json"})
    r = connection.getresponse()
    body = r.read()
    connection.close()
    return results(json.loads(body))[0] if r.status == 200 else f"status {r.status}"


def check(directory: Path) -> int:
    got = [ask(directory, "http://hl7.org/fhir/sid/icd-10-cm", c) for c in ("E11.9", "E11.9999")]
    print(f"A code that exists: {got[0]}. One that does not: {got[1]}")
    return 0 if got == ["valid", "invalid"] else 1


def start(directory: Path) -> int:
    """In a scope that reaches only the addresses the server has now and the runner's own resolver; without the job's environment."""
    addresses = sorted({a[4][0] for a in socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)})
    directory.mkdir(parents=True, exist_ok=True)
    command = ["env", "-i", "PATH=/usr/bin:/bin", "/usr/bin/python3", "-I", str(Path(__file__).resolve()), "serve", str(directory.resolve())]
    if os.environ.get("GITHUB_ACTIONS") == "true":
        command = ["sudo", "systemd-run", "--scope", "--quiet", "--collect", "-p", "IPAddressDeny=any",
                   "-p", f"IPAddressAllow=127.0.0.0/8 ::1/128 {' '.join(addresses)}", "-p", "MemoryMax=512M", "-p", "TasksMax=128",
                   "setpriv", "--reuid", str(os.getuid()), "--regid", str(os.getgid()), "--clear-groups", "--no-new-privs", "--", *command]
    with open(directory / "proxy.log", "ab") as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and process.poll() is None:
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(str(directory / "tx.sock"))
            print(f"Listening; the way out is to {HOST} ({', '.join(addresses)})")
            return 0
        except OSError:
            time.sleep(0.1)
    print((directory / "proxy.log").read_text(), file=sys.stderr)
    return 1


def relay(path: str, command: list[str]) -> int:
    def pump(a: socket.socket, b: socket.socket) -> None:
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        # Only this direction has ended: the answer may still be on its way.
        try:
            b.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def join(client: socket.socket) -> None:
        with client, socket.socket(socket.AF_UNIX) as outside:
            try:
                outside.connect(path)
            except OSError:
                return
            back = threading.Thread(target=pump, args=(outside, client), daemon=True)
            back.start()
            pump(client, outside)
            back.join()

    def accept(listener: socket.socket) -> None:
        while True:
            threading.Thread(target=join, args=(listener.accept()[0],), daemon=True).start()
    threading.Thread(target=accept, args=(socket.create_server(("127.0.0.1", 8080), backlog=64),), daemon=True).start()
    return subprocess.run(command).returncode


def main() -> int:
    if len(sys.argv) >= 4 and sys.argv[1] == "relay":
        return relay(sys.argv[2], sys.argv[3:])
    if len(sys.argv) != 3 or sys.argv[1] not in ("serve", "start", "check"):
        sys.exit(__doc__)
    directory = Path(sys.argv[2])
    if sys.argv[1] == "serve":
        serve(directory).serve_forever()
    return (start if sys.argv[1] == "start" else check)(directory)


if __name__ == "__main__":
    sys.exit(main())
