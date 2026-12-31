"""Offline tests of the order of versions (item 13.3)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from versions import is_affected  # noqa: E402


def ranges(*pairs):
    return [{"introduced": a, "fixed": b} for a, b in pairs]


class VersionTests(unittest.TestCase):
    def check(self, scheme, ecosystem, affected, cases):
        for version, expected in cases.items():
            with self.subTest(scheme=scheme, version=version):
                self.assertIs(is_affected(version, affected, scheme, ecosystem), expected)

    def test_python(self):
        self.check("pypi", "pypi", ranges(("1.2", "1.10"), ("3.0", None)),
                   {"1.1": False, "1.2": True, "1.9.9": True, "1.10": False, "1.10rc1": True, "2.9": False, "3.0": True,
                    "3.0.post1": True, "9": True, "1.1.1k": None})
        self.check("pypi", "pypi", ranges((None, "1")), {"0.1": True, "1": False})

    def test_numbers(self):
        self.check("numeric", None, ranges(("1.2.0", "1.10.0"), ("3.0.0", None)),
                   {"1.1.0": False, "1.2.0": True, "1.9.9": True, "1.10.0": False, "2.9.0": False, "3.0.0": True})
        # Nothing is assumed about a suffix or a missing part.
        self.check("numeric", None, ranges(("1.2.0", "1.10.0")),
                   {"1.3": None, "1.3.0-rc1": None, "1.3.0a": None, "v1.3.0": None, "": None, "1.3.0-DEV": None, "١.٣.٠": None})

    def test_letters_are_corrections_in_openssl(self):
        affected = ranges(("1.1.1", "1.1.1l"))
        self.check("openssl", None, affected, {"1.1.0l": False, "1.1.1": True, "1.1.1a": True, "1.1.1k": True, "1.1.1l": False,
                                               "1.1.1w": False, "1.1.1za": False, "3.0.0": False, "3.0.0a": None, "1.1.1-pre1": None,
                                               "1.1.1k-9.el8": None, "1.1.1k  FIPS": None})
        self.check("openssl", None, ranges(("1.0.2", "1.0.2zb")), {"1.0.2z": True, "1.0.2za": True, "1.0.2zb": False})

    def test_the_same_text_in_another_ecosystem(self):
        """Python reads 1.1.1a as an alpha of 1.1.1. For the library it is a later version, and affected."""
        self.assertIs(is_affected("1.1.1a", ranges(("1.1.1", "1.1.1b")), "openssl", None), True)
        self.assertIs(is_affected("1.1.1a", ranges(("1.1.1", "1.1.1b")), "pypi", None), None)

    def test_a_scheme_is_only_for_its_kind_of_package(self):
        affected = ranges((None, "2.0.0"))
        for scheme, ecosystem in (("pypi", "maven"), ("pypi", "generic"), ("numeric", "maven"), ("numeric", "pypi"),
                                  ("numeric", "rpm"), ("openssl", "deb"), ("other", None), ("maven", "maven"), ("rpm", "rpm")):
            with self.subTest(scheme=scheme, ecosystem=ecosystem):
                self.assertIsNone(is_affected("1.0.0", affected, scheme, ecosystem))

    def test_one_range_that_cannot_be_compared(self):
        self.assertIs(is_affected("1.5.0", ranges(("1.0.0", "1.4.x"), ("1.5.0", "1.6.0")), "numeric", None), True)
        self.assertIsNone(is_affected("1.5.0", ranges(("1.0.0", "1.6-beta"), ("2.0.0", None)), "numeric", None))
        self.assertIs(is_affected("1.5.0", ranges(("1.6.0", "1.7-beta")), "numeric", None), False, "it starts later")


if __name__ == "__main__":
    unittest.main(verbosity=2)
