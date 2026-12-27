# Transparent multisig tutorial

For ordinary spendable transparent UTXOs, a dedicated rescue container is not needed.

1. Create a transparent order for the selected stream. Enter an independently verified recipient, amount and acceptable fee. Ensure inputs are spendable, not restricted coinbase.
2. Inspect unsigned transaction HEX and redeem script. Share the signing link and PIN securely with configured signers; do not share the coordinator owner token.
3. Each signer decodes and verifies the same transaction locally, then signs with their own wallet. Submit only signed HEX.
4. Coordinator validates matching inputs/outputs for each signature, combines signatures and verifies the prescribed quorum. If details changed, discard the signing round.
5. Broadcast through the trusted reference node only after authorization. Save TXID and independently verify confirmations. Reconcile existing broadcast status before retrying.
