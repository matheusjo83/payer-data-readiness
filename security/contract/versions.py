"""Which of two versions is earlier, for the schemes whose rules are published (ADR 0013).

There is no general order of versions. "1.1.1a" comes after "1.1.1" for OpenSSL and before it for
Python, where it is an alpha. So a comparison needs the scheme, stated by the source of the
advisories, and that scheme has to fit the package. Everything else is None, which nobody may read as
"not affected": Maven, RPM and Debian versions, for example, have orders of their own that are not here."""

import re

from packaging.version import InvalidVersion, Version

# The schemes, and the kinds of package each one can be used for (None: no package manager known).
SCHEMES = {"pypi": {"pypi"}, "numeric": {None, "generic", "github"}, "openssl": {None, "generic", "github"}}


def key(version: str, scheme: str):
    """What orders the version within its scheme, or None if the version is not written in it."""
    if scheme == "pypi":            # PEP 440
        try:
            return Version(version)
        except InvalidVersion:
            return None
    if scheme == "numeric":         # numbers and dots only: no suffix is interpreted
        return tuple(map(int, version.split("."))) if re.fullmatch(r"[0-9]+(\.[0-9]+)*", version) else None
    if scheme == "openssl":         # up to 1.1.1, corrections are letters: 1.0.2, 1.0.2a ... 1.0.2z, 1.0.2za
        m = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)(z?[a-z]?)", version)
        if not m or (int(m[1]) >= 3 and m[4]):
            return None
        return int(m[1]), int(m[2]), int(m[3]), m[4]
    return None


def before(a: str, b: str, scheme: str) -> bool | None:
    x, y = key(a, scheme), key(b, scheme)
    # "1.3" and "1.3.0" may or may not be the same release: only its project knows.
    if x is None or y is None or (scheme == "numeric" and len(x) != len(y)):
        return None
    return x < y


def is_affected(version: str, ranges: list[dict], scheme: str, ecosystem: str | None) -> bool | None:
    """Is the version in one of the ranges? None if that cannot be told: the scheme is not of this kind
    of package, or a version that decides it is not written in the scheme."""
    if ecosystem not in SCHEMES.get(scheme, ()) or key(version, scheme) is None:
        return None
    answers = []
    for r in ranges:
        too_early = False if r["introduced"] is None else before(version, r["introduced"], scheme)
        not_fixed = True if r["fixed"] is None else before(version, r["fixed"], scheme)
        if too_early is True or not_fixed is False:
            answers.append(False)
        else:
            answers.append(None if None in (too_early, not_fixed) else True)
    return True if True in answers else None if None in answers else False
