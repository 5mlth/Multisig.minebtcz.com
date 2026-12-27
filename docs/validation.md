# Validation notes

This public source package was assembled without importing production runtime directories.
Local syntax checks: 87 Python files (AST), 67 shell scripts (bash -n), 16 JavaScript files (node --check); all passed at packaging time.

Local tests:
- Generic configuration and contact permission checks: 2 passed.
- Funding CAPTCHA, anti-flood and stream notice: 9 passed.
- Discord panel retention: 2 passed.
- Contact status/visibility: 1 passed.
- Plain reply behavior: 6 passed.
- Room sync test script exited successfully.

Discord-dependent deletion/native reply tests could not run because discord.py is not installed in the packaging environment. The bot Dockerfile installs that dependency. Docker, actual blockchain transactions and live Discord were not available; no end-to-end deployment is certified. Legacy historical tests may assume previous deployments or fixtures and should not be treated as a release gate until updated.

The example URLs ending in .invalid are placeholders; configure your origin, explorer and host environment before use. Some legacy helper scripts retain these example defaults and need explicit deployment configuration.

Source-only secret checks are not a comprehensive security audit. Review all code, dependencies, host-level scripts, configuration, and git staged files prior to publishing or deploying. Do not use real funds during validation.
