# Keyholder tutorial

Your SSH identity authenticates to the hub; your wallet key authorizes wallet activity; your Shamir fragment participates in recovery. These are different credentials.

1. Generate your SSH identity on your own device. Give the operator only its public key. Verify the SSH host fingerprint out of band.
2. Connect with ssh -tt -i ~/.ssh/YOUR_KEY btcz-rescue-start@YOUR_HOST.
3. Choose the stream or order. Check destination, inputs, amount, fee and quorum against the approved plan. Do not sign an unknown order.
4. For normal transparent signing, sign locally and send only signed HEX. For special coinbase rescue, understand the distinct trust model and verified isolated signing jail.
5. Check the final transaction and receipt independently.
6. To communicate, choose SSH hub option 9 and open the one-time chat URL. If your public SSH key changes, reconnect with the new identity and reverify contacts as needed.
