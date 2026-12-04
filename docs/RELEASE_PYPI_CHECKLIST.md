# PyPI release checklist — Veristack 1.0.0

This checklist covers the **release-ready** state of the repository. Building, checking and local smoke tests are agent-executable; **tagging, publishing and creating GitHub Releases are human actions** and must not be performed by an agent.

## 1. Preconditions (all must be green)

```bash
cd /Users/jackson/veristack
uv sync
make check
make paper
make llm-eval-dry          # offline harness validation; zero API calls
git status --short         # no unexpected generated artifacts
```

`make paper` must produce a 10-page main report and a 5-page addendum with zero Overfull/Underfull warnings. The LLM table in `paper/tables/generated_llm_eval_table.tex` must remain an explicit *PENDING* table unless a real API-backed `make llm-eval` run has produced `benchmarks/llm_eval_results.json`.

## 2. Build and verify artifacts locally

```bash
make dist                  # uv build --all-packages --out-dir dist
make dist-check            # metadata, entry point, demo assets, artifact hygiene
```

Expected: six wheels and six sdists. The root wheel `veristack-1.0.0-py3-none-any.whl` declares Apache-2.0 (SPDX), Python `>=3.12`, Homepage/Repository/Issues URLs, and depends on the five workspace distributions. No `.external_data/`, `.sources/`, `bench_data/` or `paper/*.pdf` may appear in any artifact.

Local wheel smoke test (no network required if third-party dependencies are already available):

```bash
ISO=$(mktemp -d /tmp/veristack-release.XXXXXX)
uv venv --python 3.13 "$ISO/env"
uv pip install --python "$ISO/env/bin/python" --find-links dist dist/veristack-1.0.0-py3-none-any.whl
cd /tmp && "$ISO/env/bin/veristack" --version && "$ISO/env/bin/veristack" demo --out "$ISO/demo"
```

Acceptance: `veristack 1.0.0`; a self-contained `index.html` (~12 KB, no external URL, script, link or image tag); completion in well under 10 seconds.

## 3. Upload order (human action)

Publish workspace dependencies first so the root distribution is always resolvable:

1. `veristack-core-data` 1.0.0
2. `veristack-analysis` 1.0.0
3. `veristack-certify` 1.0.0
4. `veristack-enterprise` 1.0.0
5. `veristack-unified` 1.0.0 (provides the `veristack` console script)
6. `veristack` 1.0.0 (umbrella distribution)

**Trusted Publishing (recommended):** configure a PyPI pending publisher for each of the six project names with repository `Jackxiaozhiren/veristack`, workflow `release.yml`, environment `pypi`; use `pypa/gh-action-pypi-publish@release/v1` with `permissions: id-token: write`. No token is stored in the repository.

**API-token fallback:** create a project-scoped token and run
`uv publish --token "$PYPI_TOKEN" dist/<artifact>` per artifact, or `twine upload dist/*` after `python -m pip install twine`.

## 4. Tag and GitHub Release (human action)

```bash
git tag -a v1.0.0 -m "Veristack 1.0.0"
git push origin v1.0.0
gh release create v1.0.0 \
  paper/technical_report.pdf \
  paper/external_validity_addendum.pdf \
  --title "Veristack 1.0.0" --generate-notes
```

Attach both PDFs and, when a real LLM evaluation has been run, `benchmarks/llm_eval_results.json` plus `paper/tables/generated_llm_eval_table.md`.

## 5. Post-publish verification (human action)

Wait for PyPI indexing, then from a clean directory:

```bash
uvx veristack --version
cd /tmp && uvx veristack demo --out ./veristack-pypi-smoke
```

Confirm the HTML report contains no CDN reference and that the printed certification status is `CERTIFIED` at `beta=0.05`.

## Offline verification note

This checkout was built and validated without network access. A completely fresh `uv pip install --offline` could not resolve third-party wheels because the local uv cache lacks those artifacts; the local smoke test therefore used a temporary copy of an already-provisioned virtual environment with all six freshly built wheels reinstalled (`--reinstall --no-deps`) and was executed outside the repository. Module origins were confirmed to point into the temporary environment, not the source tree. The post-publish `uvx` step above is the authoritative zero-clone check.
