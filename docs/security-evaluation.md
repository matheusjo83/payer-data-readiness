# Evaluating the baseline yourself

How to use the [security contract](adr/0013-security-contract.md) with identities and decisions of your own. The repository approves nothing: [`security/contract/trust.json`](../security/contract/trust.json) names no
identity, so an evaluation without yours refuses every artifact. An approval that somebody else gave, the maintainer's included, is not in the repository and is not yours. The project's tests need none of this.

1. **Documents, in a directory outside the repository:** inventory, content, scans, KEV snapshot, provenance, executions, publications and evidence, as `contract.schema.json` defines them. `collect.py` and `scan.py` help with them. `observe.py` lists what each file says it has, and `content` answers for each name and file of that list; the evaluation reads the files again (`--artifacts`) and compares. The scan, its database and the KEV list count for 24 hours.
2. **Identities:** your own copy of `trust.json`, in another directory. An identity says who, or which source, you accept for one file, by digest. A trust file inside the evaluated directory is refused.
3. **Decisions, exceptions and the P3 approval:** one for each vulnerability, file, architecture and context, with your name and an end. Nothing renews them.
4. **The run of the context:** `make local-sandbox` writes the record of its containers. It counts for 30 days.
5. **Evaluate, then approve the result by its digest:**

   ```bash
   python security/contract/policy.py evaluate DIRECTORY --context local-sandbox --execution NAME --trust TRUST.json \
     --artifacts FILES --sources ARCHIVES --rebuilds BUILDS.json --configurations PROFILES --runs RUNS
   python security/contract/policy.py check-approval DIRECTORY --context local-sandbox --trust TRUST.json
   ```

`result.json` has the digests of the rules, of the identities and of each document. So a change in any of them gives another result, and the approval of the earlier one does not count. To tie it to a commit, name the commit and its tree in a record of `evidence`.

**When something ends.** After an end date, `evaluate` refuses the baseline and names what is missing; nothing has to be scheduled for that. It says so only when somebody runs it. Whoever approves writes the first end date down where they will see it, and runs the evaluation again before each use that depends on it.
