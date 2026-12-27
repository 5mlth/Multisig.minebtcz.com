# Keyholder Chat tutorial

The private chat is installed by the main multisig installer as a separate Compose project at /opt/btcz-multisig-chat. It needs six configured SSH public keys and stream membership; no wallet private keys.

1. Set the HTTPS origin in the main .env, install with the main guide and include the chat Nginx snippet.
2. Authenticate to your SSH hub and select option 9. Open the single-use link within two minutes; never forward it.
3. Use General for discussion and BP/ZF/MG for stream-specific discussion. Reply preserves a message reference, and pin keeps important messages accessible. Use the notification panel and mute option.
4. Register and verify email and Z-Text contact. Grey icons mean unavailable; illuminated icons show the configured/available server status, not proof of reading.
5. Submit a test funding proposal at /chat/request, choose a stream and solve the CAPTCHA. Keep the reference. Verify a minimal notice appears in General and the private Discord relay, without disclosing private proposal details.
6. Discord-origin messages and replies show source icons. Test deletion of a source and its bridge-owned replica. Email and confirmed blockchain memos cannot be remotely erased.
7. For urgent contact use authorized participants only. See the messaging bridge tutorial for native wallet payments; do not use tipbots.
