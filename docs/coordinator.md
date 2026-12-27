# Coordinator tutorial

## Prepare
Set up a trusted BitcoinZ reference node, matching binaries and parameter/cache directories. Verify synchronization and disk space. Register all six SSH public keys and each stream's real address and redeem script locally; never copy private keys into the repository.

## Connect and build the plan
Connect to your own SSH hub with your personal SSH key:
    ssh -tt -i ~/.ssh/YOUR_KEY btcz-rescue-start@YOUR_HOST

Select the relevant menu option and stream. Review inputs, destination, fees and quorum together. For coinbase rescue, use a separate clean host with disposable rescue container. Follow the hub-generated WireGuard setup link, verify host ID and VPN peer, then bootstrap. Wait until node readiness is confirmed.

## Coinbase flow
If three participants are required, all three must authorize independently. In the existing design, the necessary spending keys are temporarily centralized in an isolated rescue node. This is not trustless threshold signing; proceed only with informed agreement. Verify the recovery backup before moving funds. Shield coinbase to the isolated Z wallet; track the operation and confirmations. Return funds to the verified original multisig destination and verify on-chain receipt and zero residual balance before cleanup. Do not wipe a container holding unreturned funds.

## Recovery and monitoring
Use the dashboard to check reference/template heights, statuses, TXIDs and confirmations. The three Shamir fragments are separate sensitive credentials: don't send them by chat, email or Discord. After host failure, recover in a fresh isolated node with all required participants. Verify derived address and rescan before considering a return. Preserve private audit receipts and clean up only after reconciliation.
