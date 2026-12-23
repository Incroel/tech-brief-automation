# Security Policy

## Reporting a vulnerability

Please report security vulnerabilities privately through GitHub's
[private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
for this repository (Security → Advisories → Report a vulnerability).
Do not open a public issue for a suspected vulnerability, and do not
include secrets, tokens, or proof-of-concept credentials in any report.

The only supported version is the default branch (`main`).

## Handling secrets

API keys and tokens for this project are supplied exclusively through
GitHub Actions secrets or environment variables at runtime. They are
never stored in this repository. If you believe a credential has been
exposed, rotate it immediately and notify us via the channel above.
