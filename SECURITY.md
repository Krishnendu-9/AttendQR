# Security Policy

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| latest  | :white_check_mark: |

## Reporting a Vulnerability

Security is a high priority for this project. If you discover a vulnerability or security issue, please do not disclose it publicly in issues or pull requests.

Instead, please report it privately:
- Open a GitHub Private Security Advisory via **Security > Report a vulnerability**, or
- Contact the project maintainers directly via email.

Please provide:
1. Description of the vulnerability and its potential impact.
2. Step-by-step instructions or proof-of-concept to reproduce the behavior.
3. Suggested fix or mitigation, if available.

We will acknowledge receipt within 48 hours and work with you to release a fix promptly.

## Sign-in throttling

Failed sign-ins are counted per account and address (5 in 10 minutes), per account (30 an hour, except from a browser that has signed in to that account before, so nobody can lock the owner out), and per address across all accounts (100 in 10 minutes). Behind campus NAT on a public deployment the whole campus shares one address, so the last limit can pause every sign-in from campus; raise `LOGIN_IP_TOTAL_FAILURE_LIMIT` or set it to `0` there. Details are in [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).

## Dependency auditing

CI runs `pip-audit` against `requirements.lock` on every push, on every pull request, and every Monday, because new advisories appear without any change here.

- **Scope: what ships.** Only `requirements.lock` is audited, which is everything the server runs. Dev tools (pytest, linters, pip-audit) and pip itself never run in production, so findings there would only be noise.
- **Threshold: any known advisory in that scope fails the job.** There is no severity cut-off, for two reasons. Many Python advisories carry no severity score, so a cut-off would quietly pass them. And severity does not say whether this app reaches the vulnerable code, which is the question that matters. The lock is about 25 packages, all loaded in the server, and a fix is usually a one-line version bump, so failing on everything stays manageable.
- **Fix by upgrading.** Bump the version in `requirements.lock`, run the tests, and commit. If an advisory looks unreachable but a fix exists, still upgrade rather than ignore it.
- **Ignore only when there is no usable fix.** Add `--ignore-vuln <ID>` to the audit step, with a comment saying why the code path is not reachable here and a date to check again. Remove it once a fix is released.
- The audit is a separate job, so a newly published advisory shows up as "Dependency audit" failing, not as failed tests.
- **Updates.** Dependabot (`.github/dependabot.yml`) opens weekly pull requests for newer versions of the Python
  packages, the pinned GitHub Actions and the Docker base image (pinned to a digest). After merging a Python one,
  regenerate `requirements.lock` as its header describes, ending with `python scripts/lock_hashes.py`: every pin
  carries the hashes of its files, and CI fails if one does not.
