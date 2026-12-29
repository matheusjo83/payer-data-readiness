# Packages built here from their authors' source

Twelve Python packages with native code, or with files that a program makes, are published without a proof of their build. This project builds
them itself, from the source archives of their authors, and the lock files name the digests of the result. That is
[level P2](../../docs/adr/0013-security-contract.md) of the contract. They are cffi, PyYAML, pydantic-core, cryptography, rpds-py, dbt-extractor, MarkupSafe, msgpack, RapidFuzz,
Babel, pytz and DuckDB.

```bash
make wheels         # puts them in data/wheels: checked if they are there, built if not (about 25 minutes the first time, with Docker)
make wheels-prove   # builds each one twice, in two directories, and compares the bytes (about 40 minutes on 20 processors)
```

| File | Content |
|---|---|
| `inputs.json` | everything that goes in, by digest: the image, Rust, the build tools and the sources |
| `rebuild.py` | fetches the inputs, starts the container without network, and compares |
| `build.sh` | the recipe, run inside the container |
| `manifest.json` | what comes out: digest, licence and the libraries compiled in, with theirs |

- **No built file is in the repository or published.** The CI builds them once and keeps them in its cache. The cache is not trusted: the digest is checked when a
  file is taken from it, and again by pip.
- **The same bytes.** Two builds in two directories are equal, or their compiled code is equal and only the list of libraries, where the build tool writes the directory, differs.
  The digest in the manifest is of the build in the fixed directory.
- **DuckDB** has DuckLake and the PostgreSQL extension inside, so nothing is downloaded when it runs. Its OpenSSL and libpq are the last corrections of the series that DuckDB names.
  Its build takes up to 10 GB of memory and most of the time above: with 16 GB, run nothing else large meanwhile. In six queries it took the same time as the published package, within 5%, with the same answers.
- **PyYAML is built without its optional native part.** It then uses its own code in Python.
- **The system they need:** Linux on x86-64 with Python 3.12, and glibc 2.38 or later (Ubuntu 24.04, Debian 13). Airflow's image is older and takes the published files of
  cffi and DuckDB; it is not in the baseline.
- **A new version** changes `inputs.json`, then `manifest.json` and the lock files together. A test compares them.
- **Following their corrections is now this project's work:** no publisher will rebuild these files for it. That includes the libraries inside DuckDB.

## Proofs of what others built

`rebuild.py prove` also builds Tomcat's three libraries of the FHIR servers from Apache's source archive, without network, and compares them with the published ones: they are equal byte
for byte. The image takes the published files, which are then of level P2.

HAPI's own package has no signature and is too large for this recipe: its build takes hundreds of libraries from Maven Central. It was built once from its source at
the tag `image/v8.12.0-2` with Maven. After `fhir/hapi/replace_libraries.py`, the result is the same, byte for byte, from the published package and from that build. The libraries that Maven brings are still
their publishers' files, so this shows HAPI's own part and not theirs.
