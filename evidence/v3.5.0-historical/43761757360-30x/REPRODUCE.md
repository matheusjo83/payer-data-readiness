# Reproduce

From a clone of the repository, on a machine with Docker, Java 17 and Python 3.12:

```sh
git checkout 37861db8d24f97206030b9b158aac6885ba25642
pip install -r requirements.txt
make synthea
make scale SCALE=30
```

On GitHub: Actions > Scale benchmark > Run workflow, with the scale factor `30`, on the same runner type (`ubuntu-24.04`).

The dataset is the same when `dataset.fingerprint` in manifest.json is (it covers the legacy tables as generated, the PBM feed, Synthea's stable resource types and the code system releases). The NDC directory is downloaded weekly: to use the same one, run in the same ISO week or pass the workflow's `terminology_week`, while its cache lasts.

This package was built after the run, from its artifacts and logs: see LIMITATIONS.md for what could not be established.
