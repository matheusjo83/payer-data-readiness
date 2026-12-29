# Packages built here from their authors' source

cffi, PyYAML and pydantic-core are published without any proof of who built them, and dbt or the token library needs each one. This project builds
them itself, from the source archives their authors publish, and the lock files name the digests of the result. That is
[level P2](../../docs/adr/0013-security-contract.md) of the contract.

```bash
make wheels         # puts them in data/wheels: checked if they are there, built if not (about 2 minutes, with Docker)
make wheels-prove   # builds each one twice, in two directories, and compares the bytes
```

| File | Content |
|---|---|
| `inputs.json` | everything that goes in, by digest: the image, Rust, the build tools and the three sources |
| `rebuild.py` | fetches the inputs, starts the container without network, and compares |
| `build.sh` | the recipe, run inside the container |
| `manifest.json` | what comes out: digest, licence and, for pydantic-core, the 88 Rust libraries with theirs |

- **No built file is in the repository or published.** The CI builds them once and keeps them in its cache. The cache is not trusted: the digest is checked when a
  file is taken from it, and again by pip.
- **The same bytes.** cffi and PyYAML are equal in two builds in two directories. pydantic-core's compiled code is equal too, and the package differs only in the list of its libraries,
  where the build tool writes the directory. The digest in the manifest is of the build in the fixed directory, and other builds from nothing gave it again.
- **PyYAML is built without its optional native part.** It then uses its own code in Python.
- **The system they need:** Linux on x86-64 with Python 3.12, and glibc 2.38 or later for cffi (Ubuntu 24.04, Debian 13). Airflow's image is older and takes cffi's published
  file; it is not in the baseline.
- **A new version** changes `inputs.json`, then `manifest.json` and the lock files together. A test compares them.
- **Following their corrections is now this project's work:** no publisher will rebuild these files for it.
