"""Replace libraries in the server's package, for their own next versions, and take out classes that nothing in it uses
(fhir/hapi/Dockerfile).

    python replace_libraries.py WAR NEW_WAR JAR...

The classes are those of UNUSED: code with a published correction whose library has no corrected version that is free to
download. If a class outside the listed ones comes to name them, there is no new package: they would be in use, and need the
correction itself. Each JAR is NAME-VERSION.jar, and WAR has to hold exactly one other version of NAME. Everything else is copied as it is,
in the same order. The libraries stay uncompressed, because the server's loader asks for it."""

import io
import re
import shutil
import struct
import sys
import zipfile
from pathlib import Path

LIB = "WEB-INF/lib/"
INDEX = "WEB-INF/classpath.idx"
_MVC, _BOOT = "org/springframework/web/servlet/", "org/springframework/boot/"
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


def still_named(war: Path) -> list[str]:
    """Who names a class that was taken out, and is not listed as allowed; and who calls what only they answered."""
    out = {start: allowed for library in UNUSED.values() for start, allowed in library.items()}
    problems = []

    def look(where: str, name: str, data: bytes) -> None:
        for target in named(data):
            for start, allowed in out.items():
                if target.startswith(start) and not name.startswith(allowed or ("\0",)):
                    problems.append(f"{where}: {name} names {target}")
            for start, own in UNCALLED.items():
                if target.startswith(start) and not name.startswith(own):
                    problems.append(f"{where}: {name} uses {target}")

    with zipfile.ZipFile(war) as z:
        for path in z.namelist():
            if path.endswith(".class"):
                look("the server", path, z.read(path))
            elif path.endswith(".jar"):
                with zipfile.ZipFile(io.BytesIO(z.read(path))) as jar:
                    for name in jar.namelist():
                        if name.endswith(".class"):
                            look(path, name, jar.read(name))
    return problems


def library(path: str) -> str:
    found = re.fullmatch(re.escape(LIB) + r"(.+?)-\d[\w.]*\.jar", path)
    return found[1] if found else ""


def replace(war: Path, target: Path, jars: list[Path]) -> dict[str, str]:
    with zipfile.ZipFile(war) as old, zipfile.ZipFile(target, "w") as new:
        there = [i.filename for i in old.infolist()]
        swap = {}
        for jar in jars:
            name = re.fullmatch(r"(.+?)-\d[\w.]*\.jar", jar.name)[1]
            found = [p for p in there if re.fullmatch(re.escape(LIB + name) + r"-\d[\w.]*\.jar", p)]
            if len(found) != 1 or found[0] == LIB + jar.name:
                raise SystemExit(f"{name}: {found or 'not there'}, one other version expected")
            swap[found[0]] = jar
        for item in old.infolist():
            if item.filename in swap:
                jar = swap[item.filename]
                info = zipfile.ZipInfo(LIB + jar.name, item.date_time)
                info.external_attr = item.external_attr
                new.writestr(info, jar.read_bytes(), zipfile.ZIP_STORED)
            elif library(item.filename) in UNUSED:
                info = zipfile.ZipInfo(item.filename, item.date_time)
                info.external_attr = item.external_attr
                new.writestr(info, trimmed(library(item.filename), old.read(item)), zipfile.ZIP_STORED)
            elif item.filename == INDEX:
                text = old.read(item).decode()
                for path, jar in swap.items():
                    if text.count(f'"{path}"') != 1:
                        raise SystemExit(f"{path} is not once in {INDEX}")
                    text = text.replace(f'"{path}"', f'"{LIB}{jar.name}"')
                new.writestr(item, text, item.compress_type)
            else:
                with old.open(item) as source, new.open(item, "w") as copy:
                    shutil.copyfileobj(source, copy, 1 << 20)
    return {path: jar.name for path, jar in swap.items()}


if __name__ == "__main__":
    for path, name in replace(Path(sys.argv[1]), Path(sys.argv[2]), [Path(p) for p in sys.argv[3:]]).items():
        print(f"{path} -> {name}")
    if found := still_named(Path(sys.argv[2])):
        raise SystemExit("\n".join(["Classes that were taken out are used:", *found[:20]]))
