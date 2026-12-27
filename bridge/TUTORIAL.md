# Z-Text and email bridge tutorial

Use a separate message wallet, never a reserve, signer or Canopy wallet. Test only with expendable funds.

1. Install chat first. Copy settings.example to .env in this directory and chmod 600. Supply dedicated RPC host, port and login. Set BRIDGE_UID and BRIDGE_GID to the chat service UID/GID (id -u btcz-chat and id -g btcz-chat). Set BRIDGE_WALLET_DEDICATED=YES only after confirming wallet isolation.
2. Run sudo bash install.sh. Check docker logs --tail 40 btcz-ztext-bridge locally; do not share wallet-related logs.
3. For email add fields from chat/smtp.env.example and chat/imap.env.example to the installed private chat .env. Set correct mail domain, TLS SMTP and dedicated IMAP reply mailbox, then restart chat. Verify ownership of contact email addresses.
4. Request an emergency notice. For Z-Text, pay exactly the displayed invoice once with a native wallet supporting small transfers. Do not use a tipbot. Payment confirmation, dispatch, receipt and human reading are separate states.
5. For excess payment, stop. Use the refund flow with your own verified refund destination; wait for operator approval following invoice and transaction reconciliation. Never approve solely by reference. The public release disables the incident-specific historical recovery path.
6. Reply with a test memo to the designated reply address. Verify authorized plain replies appear in General and relay to private Discord with the shield icon. For email reply from the verified mailbox and check the envelope icon. Relayed channels are not end-to-end encrypted. Never include keys or recovery fragments.
