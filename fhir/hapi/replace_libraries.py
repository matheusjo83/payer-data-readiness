"""Replace libraries in the server's package, for their own next versions, and take out libraries and classes that nothing in it
uses (fhir/hapi/Dockerfile).

    python replace_libraries.py WAR NEW_WAR JAR...

The classes are those of UNUSED: code with a published correction whose library has no corrected version that is free to
download. If a class outside the listed ones comes to name them, there is no new package: they would be in use, and need the
correction itself. REMOVED are two whole parts that this project does not use: the test page for browsers, and the server for
language models' tools, which answers without any authorization. Nothing left in the package may name a class of theirs.

Each JAR is NAME-VERSION.jar, and WAR has to hold exactly one other version of NAME, or one of the same major version. The new
package has the content and nothing of where and when WAR was built: one built here from HAPI's source gives the same bytes as
the one HAPI published (security/rebuilds/README.md). The libraries stay uncompressed, because the server's loader asks for it."""

import io
import re
import struct
import sys
import zipfile
from pathlib import Path, PurePosixPath

LIB = "WEB-INF/lib/"
CLASSES = "WEB-INF/classes/"
INDEX, LAYERS, MANIFEST = "WEB-INF/classpath.idx", "WEB-INF/layers.idx", "META-INF/MANIFEST.MF"
DATE = (2026, 1, 1, 0, 0, 0)
_MVC, _BOOT = "org/springframework/web/servlet/", "org/springframework/boot/"
# The libraries by name, and the starts of the other files' names.
REMOVED_LIBRARIES = {
    # The test page and what its pages load in a browser.
    "hapi-fhir-testpage-overlay", "awesome-bootstrap-checkbox", "Eonasdan-bootstrap-datetimepicker", "jquery", "jstimezonedetect",
    "moment", "select2",
    # The page of the OpenAPI description, which the image turns off, and libraries for a browser that nothing names.
    "swagger-ui", "ace-builds", "bootstrap", "font-awesome", "popper.js",
    # The server of tools (Model Context Protocol).
    "mcp", "mcp-annotations", "mcp-core", "mcp-json-jackson2", "spring-ai-autoconfigure-mcp-server-common", "spring-ai-commons",
    "spring-ai-mcp", "spring-ai-mcp-annotations", "spring-ai-model", "spring-ai-starter-mcp-server", "spring-ai-template-st",
}
REMOVED_FILES = ("js/", "css/", "img/", "WEB-INF/templates/", "WEB-INF/hapi-fhir-tester-application-context.xml",
                 "META-INF/maven/ca.uhn.hapi.fhir/hapi-fhir-testpage-overlay/", CLASSES + "ca/uhn/fhir/to/",
                 CLASSES + "ca/uhn/fhir/jpa/starter/common/FhirTesterConfig", CLASSES + "ca/uhn/fhir/jpa/starter/mcp/",
                 CLASSES + "ca/uhn/fhir/rest/server/Mcp")
# Library: {start of the classes' names: the only other classes that may name them}. Those either never run without the
# classes taken out (Spring Security is not in the package) or name them in a method that nothing calls.
UNUSED = {
    "spring-webmvc": {
        _MVC + "view/xslt/": (),
        _MVC + "function/SseServerResponse": (_MVC + "function/ServerResponse.class",),
        _MVC + "mvc/method/annotation/ResponseBodyEmitterReturnValueHandler$Fragment":
            (_MVC + "mvc/method/annotation/ResponseBodyEmitterReturnValueHandler",),
    },
    "spring-boot-autoconfigure": {
        _BOOT + "autoconfigure/security/servlet/PathRequest": (),
        _BOOT + "autoconfigure/security/reactive/PathRequest": (),
        _BOOT + "autoconfigure/security/servlet/StaticResourceRequest": (),
        _BOOT + "autoconfigure/security/reactive/StaticResourceRequest": (),
    },
    "spring-boot-actuator-autoconfigure": {
        _BOOT + "actuate/autoconfigure/security/servlet/EndpointRequest":
            (_BOOT + "actuate/autoconfigure/security/servlet/ManagementWebSecurityAutoConfiguration",),
        _BOOT + "actuate/autoconfigure/security/reactive/EndpointRequest":
            (_BOOT + "actuate/autoconfigure/security/reactive/ReactiveManagementWebSecurityAutoConfiguration",),
    },
}
# Who may call what is left behind: nobody.
UNCALLED = {_MVC + "function/ServerResponse$SseBuilder": _MVC + "function/", _MVC + "view/FragmentsRendering": _MVC}


def named(data: bytes) -> set[str]:
    """The classes that a compiled class names: the whole of its constants of text, taken apart."""
    count, at, found = struct.unpack(">H", data[8:10])[0], 10, set()
    size = {3: 4, 4: 4, 5: 8, 6: 8, 7: 2, 8: 2, 9: 4, 10: 4, 11: 4, 12: 4, 15: 3, 16: 2, 17: 4, 18: 4, 19: 2, 20: 2}
    left = count - 1
    while left > 0:
        tag = data[at]
        if tag == 1:
            length = struct.unpack(">H", data[at + 1:at + 3])[0]
            for name in re.findall(r"[\w$]+(?:/[\w$]+)+", data[at + 3:at + 3 + length].decode("utf-8", "replace")):
                found.update((name, name.removeprefix("L")))    # in a method's signature a class begins with L
            at += 3 + length
        else:
            at += 1 + size[tag]
        left -= 2 if tag in (5, 6) else 1       # a long number takes two places
    return found


def trimmed(name: str, data: bytes) -> bytes:
    """The library without its unused classes, in the same order."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as new:
        for start in UNUSED[name]:
            if not any(i.startswith(start) for i in old.namelist()):
                raise SystemExit(f"{name}: no class starts with {start}")
        for item in old.infolist():
            if not item.filename.startswith(tuple(UNUSED[name])):
                new.writestr(item, old.read(item), item.compress_type)
    return out.getvalue()


def classes(path: str, data) -> dict[str, bytes]:
    """The compiled classes of one file of the package, by name."""
    if path.endswith(".class"):
        return {path.removeprefix(CLASSES): data()}
    if not path.endswith(".jar"):
        return {}
    with zipfile.ZipFile(io.BytesIO(data())) as jar:
        return {n: jar.read(n) for n in jar.namelist() if n.endswith(".class")}


def removed(path: str) -> bool:
    return library(path) in REMOVED_LIBRARIES or path.startswith(REMOVED_FILES)


def still_named(war: Path, original: Path) -> list[str]:
    """Who names a class that was taken out, and is not listed as allowed; and who calls what only they answered."""
    out = {start: allowed for library in UNUSED.values() for start, allowed in library.items()}
    problems, there, gone = [], set(), set()
    with zipfile.ZipFile(original) as z:
        for path in filter(removed, z.namelist()):
            gone.update(n.removesuffix(".class") for n in classes(path, lambda path=path: z.read(path)))
    with zipfile.ZipFile(war) as z:
        found = {(path, name): named(data) for path in z.namelist() for name, data in classes(path, lambda path=path: z.read(path)).items()}
    there = {name.removesuffix(".class") for _, name in found}
    for (where, name), targets in found.items():
        problems += [f"{where}: {name} names {t}" for t in sorted(targets & (gone - there))]
        for target in targets:
            for start, allowed in out.items():
                if target.startswith(start) and not name.startswith(allowed or ("\0",)):
                    problems.append(f"{where}: {name} names {target}")
            for start, own in UNCALLED.items():
                if target.startswith(start) and not name.startswith(own):
                    problems.append(f"{where}: {name} uses {target}")
    return problems


def library(path: str) -> str:
    found = re.fullmatch(re.escape(LIB) + r"(.+?)-\d[\w.-]*\.jar", path)
    return found[1] if found else ""


def version(name: str, path: str) -> str:
    return path.rsplit("/", 1)[-1].removeprefix(f"{name}-").removesuffix(".jar")


def swaps(there: list[str], jars: list[Path]) -> dict[str, Path]:
    """Which library of the package each new one takes the place of."""
    swap = {}
    for jar in jars:
        name = library(LIB + jar.name)
        major = version(name, jar.name).split(".")[0]
        found = [p for p in there if library(p) == name]
        if len(found) > 1:
            found = [p for p in found if version(name, p).split(".")[0] == major]
        if len(found) != 1 or found[0] == LIB + jar.name:
            raise SystemExit(f"{name}: {found or 'not there'}, one other version expected")
        swap[found[0]] = jar
    return swap


def listed(text: str, gone: list[str], swap: dict[str, Path]) -> str:
    """The package's own lists of its files, as they are now."""
    lines = [line for line in text.split("\n") if not any(f'"{path}"' in line for path in gone)]
    text = "\n".join(lines)
    for path, jar in swap.items():
        if text.count(f'"{path}"') != 1:
            raise SystemExit(f"{path} is not once in a list of the package")
        text = text.replace(f'"{path}"', f'"{LIB}{jar.name}"')
    return text


def replace(war: Path, target: Path, jars: list[Path]) -> dict[str, str]:
    with zipfile.ZipFile(war) as old, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new:
        there = [n for n in old.namelist() if not n.endswith("/")]
        gone = [p for p in there if removed(p)]
        absent = REMOVED_LIBRARIES - {library(p) for p in gone} | {s for s in REMOVED_FILES if not any(p.startswith(s) for p in gone)}
        if absent:
            raise SystemExit(f"to be taken out and not there: {sorted(absent)}")
        swap = swaps(there, jars)
        # The order in which the loader finds the libraries is the package's own list, and not that of the archive, which changes.
        order = {path: at for at, path in enumerate(re.findall(r'"([^"]+)"', old.read(INDEX).decode()))}
        kept = sorted(set(there) - set(gone), key=lambda p: (p != MANIFEST, p.startswith(LIB), order.get(p, 0), p))
        # The loader looks for its directories by their own entries.
        folders = {str(parent) + "/" for path in kept for parent in PurePosixPath(path).parents if str(parent) != "."}
        for folder in sorted(folders):
            info = zipfile.ZipInfo(folder, DATE)
            info.external_attr = 0o40755 << 16
            new.writestr(info, b"")
        for path in kept:
            data = old.read(path)
            if path in swap:
                data = swap[path].read_bytes()
            elif library(path) in UNUSED:
                data = trimmed(library(path), data)
            elif path in (INDEX, LAYERS):
                data = listed(data.decode(), gone, swap if path == INDEX else {}).encode()
            elif path == MANIFEST:
                data = re.sub(rb"(?m)^Build-Time: .*\r?\n", b"", data)
            info = zipfile.ZipInfo(LIB + swap[path].name if path in swap else path, DATE)
            info.external_attr = 0o644 << 16
            new.writestr(info, data, zipfile.ZIP_STORED if path.endswith(".jar") else zipfile.ZIP_DEFLATED)
    return {path: jar.name for path, jar in swap.items()} | {path: "taken out" for path in gone if path.startswith(LIB)}


if __name__ == "__main__":
    for path, name in replace(Path(sys.argv[1]), Path(sys.argv[2]), [Path(p) for p in sys.argv[3:]]).items():
        print(f"{path} -> {name}")
    if found := still_named(Path(sys.argv[2]), Path(sys.argv[1])):
        raise SystemExit("\n".join(["Classes that were taken out are used:", *found[:20]]))
