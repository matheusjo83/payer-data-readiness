# dbt's documentation page: experimental, apart from the baseline

The project's own build of dbt-core has no `index.html` ([why](../security/rebuilds/README.md)). `make docs` and `make docs-static` still show the
lineage graph, with dbt's official package in an environment of their own, `.venv-docs`, which `dbt_docs/requirements.lock` describes.

What to know before using it:

- The page is one file with old JavaScript libraries compiled into it. Some have published vulnerabilities, and only its authors can change them. **Pending:** use it
  again in the baseline when they publish a page without them.
- It is for a look at synthetic data on your own machine. `make docs` listens on `127.0.0.1` only. Do not publish the page, and do not open one that somebody else made.
- No workflow, image, schedule or other target uses this environment, and no approval of the baseline covers it.
- The coverage report (`make coverage`) and the data quality report (`make dq-report`) do not need it.
