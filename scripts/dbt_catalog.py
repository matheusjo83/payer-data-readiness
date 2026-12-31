"""dbt's catalog of the columns that exist (target/catalog.json), without dbt's page.

    cd dbt && python ../scripts/dbt_catalog.py --profiles-dir .      the options are those of `dbt docs generate`

`dbt docs generate` first copies its page, which this project's build of dbt-core does not have. Here it copies a line of text."""

import sys
import tempfile
from pathlib import Path

import dbt.task.docs.generate as generate
from dbt.cli.main import dbtRunner

TEXT = "The page is not part of this build of dbt-core: make docs, dbt_docs/README.md\n"


def main() -> int:
    if "--static" in sys.argv:
        sys.exit("The static page needs dbt's own page: make docs-static")
    with tempfile.TemporaryDirectory() as temp:
        page = Path(temp, "index.html")
        page.write_text(TEXT)
        generate.DOCS_INDEX_FILE_PATH = str(page)
        return 0 if dbtRunner().invoke(["docs", "generate", *sys.argv[1:]]).success else 1


if __name__ == "__main__":
    sys.exit(main())
