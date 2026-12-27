# BitcoinZ Multisig Rescue — public source candidate

Single source tree for Multisig Rescue controller/WebUI, isolated rescue image, Keyholder Chat, Z-Text worker and Discord KeyBridge. Clean-install release candidate, not a migration of an existing production deployment.

| Component | Guide |
|---|---|
| Coordinator, rescue Docker, recovery | [Coordinator](docs/coordinator.md) |
| SSH keyholders | [Keyholder](docs/keyholder.md) |
| Transparent multisig | [Transparent](docs/transparent.md) |
| Private chat and funding requests | [Chat](chat/TUTORIAL.md) |
| Email / Z-Text and invoices | [Messaging bridge](bridge/TUTORIAL.md) |
| Discord and emergency contact | [KeyBridge](bot/TUTORIAL.md) |

![Architecture and transaction lifecycle](docs/architecture.webp)

## Fresh installation

1. Use a disposable Linux VPS/VM. Required: Docker Compose, SSH, WireGuard, Nginx, trusted BitcoinZ reference node, matching binaries and chain/parameter files. The controller's Docker socket access is host-root-equivalent; do not expose the controller/RPC publicly.
2. Copy this tree at /opt/btcz-multisig-docker. Review setup.py, restart.sh, SSH/sudo/network scripts, and Compose files before execution. Run bash setup.sh to generate your own .env and six public-key files. Validate each configured stream address, redeem script, membership and quorum with your trusted node and team.
3. Use expendable test wallets. On a dedicated fresh host, run bash install.sh --preserve-sessions. If prerequisites or preflight checks fail, inspect the error rather than bypassing the checks.
4. Configure a TLS reverse proxy for loopback WebUI port 3000 and chat port 3010. The public origin must match your .env. Never publish RPC, the chat socket or database.
5. Once SSH chat access works, optionally configure the separate Z-Text and Discord projects. They remain inactive until explicitly configured.

## Private configuration

No actual deployment data, wallet addresses, keyholder names, Discord IDs, SSH keys, tokens or database snapshots are intended to be distributed. Generic holder slots and stream names are structural examples only. Keep your configuration and runtime state out of Git. Never include even SSH public keys if they identify your team. Review the staged files before publication.

## Release status

Merged available Multisig base, chat/worker updates and KeyBridge v0.3.8. Original guides adapted to remove private details. This is an integration candidate, not a passed security audit or production certification. Fresh-host Docker integration and real chain/Discord tests are pending. Incident-specific legacy payment recovery is deliberately disabled; normal refund flows retained. Select a license after checking rights to code and dependencies.
