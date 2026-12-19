# Contributing to MicroRCA

## Scope of this codebase

This repository is an independent implementation of the MicroRCA pipeline
design. It runs on synthetic data with dependency-free stand-in models.
The original system, built at Megaviz, Hyderabad, during an AI internship
from June to August 2026, is not part of this repository; see the
"Background and scope" section of the README.

Contributions must keep that distinction clear:

- Do not describe the stand-ins as the Drain3, Sentence-BERT, Isolation
  Forest, LSTM-Autoencoder or XGBoost models used in the original system.
- Do not add performance or accuracy figures that were not measured with
  the code in this repository, and state the data they were measured on.

## Development setup

No dependencies are needed to run or test the project:

```bash
python3 -m unittest discover -s tests -v   # full test suite
python3 -m microrca demo                   # synthetic incidents
python3 -m microrca serve                  # HTTP API on port 8000
```

Optional linting: `pip install -r requirements-dev.txt && make lint`.

## Making changes

- Keep the original 24 pipeline tests in `tests/test_pipeline.py` passing
  and identifiable. Add new coverage in separate test files.
- Every behaviour change needs a test, including error cases and limits.
- Keep the runtime dependency-free unless a change replaces a stand-in
  with a real model. In that case the dependency goes behind the `models`
  extra in `pyproject.toml`, and the stand-in remains the default.
- Validate all caller input in `microrca/validation.py`. Do not trust
  sizes, types or numbers from the network.
- Keep output deterministic: sort with explicit tie-breaks.
- Update the README when endpoints, configuration or limits change.

## Licence

This project is licensed under the MIT License. See [LICENSE](LICENSE)
for the full text.
