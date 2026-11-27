# lexwheel

A term catalog service: curate keywords, retire them on time or feedback, attribute outcomes.

> **Status: pre-release.** Version 0.0.1 is a placeholder that reserves the package names on PyPI.
> The API is being designed and is not usable yet.

lexwheel keeps the vocabulary that keyword matchers depend on. The core package is a
single-tenant catalog with manual additions, tags, and retirement by expiry date or inactivity.
The full package adds org-level catalogs over an account-global list, a feedback-driven
lifecycle, a suggestion queue, audit and versions, and outcome attribution. It plugs into
kascade as its keyword service but has no dependency on it.

## Packages

| Package | Install | What it is |
| --- | --- | --- |
| `lexwheel-core` | `pip install lexwheel-core` | Core term catalog for lexwheel: manual curation, time-based retirement, SQLite store. |
| `lexwheel` | `pip install lexwheel` | lexwheel with multitenancy, feedback lifecycle, suggestions and outcome attribution. |

`lexwheel` depends on `lexwheel-core` and re-exports it.

## License

Apache License 2.0. Copyright 2026 Brian Dillon. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
