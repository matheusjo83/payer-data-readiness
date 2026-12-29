"""Replace libraries in the server's package, for their own next versions (fhir/hapi/Dockerfile).

    python replace_libraries.py WAR NEW_WAR JAR...

Each JAR is NAME-VERSION.jar, and WAR has to hold exactly one other version of NAME. Everything else is copied as it is,
in the same order. The libraries stay uncompressed, because the server's loader asks for it."""

import re
import shutil
import sys
import zipfile
from pathlib import Path

LIB = "WEB-INF/lib/"
INDEX = "WEB-INF/classpath.idx"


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
