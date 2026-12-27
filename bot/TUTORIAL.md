# Discord KeyBridge tutorial

Install exclusively in a private Discord channel accessible to the authorized team.

## Setup
1. Create your own Discord application/bot. Enable message content intent for native relay. Invite with only necessary permissions (view/send/read history in the designated channel; no Administrator). Explicitly deny @everyone access and permit only the authorized team role.
2. Copy .env.example to .env (mode 0600). Enter your own application, guild, single channel, approved user IDs and keyholder role ID. These are intentionally blank.
3. Create a local secrets directory and discord_token file holding your bot token. Restrict file permissions and ownership to UID/GID 10001 (container identity). Never publish the token.
4. With chat already running, execute sudo python3 activate.py. It sets new relay cursors and skips historical messages. Run docker compose up -d --build from this directory. Verify the gateway, chat link and channel privacy.

## Commands
- /keybridge services status: verify gateway/chat.
- /keybridge rooms list: list stream bindings.
- /keybridge reply: choose General/BP/ZF/MG and send to that room.
- Native Discord Reply: preserves source reference. Verify VPS copy and deletion of bridge-owned replica after deleting the original.
- /keybridge ack: explicitly acknowledge by room and message ID; stored/delivered does not mean read.
- /keybridge contact: select keyholder, Email/Z-Text, preset or custom message. Restricted to the configured private room, role and approved users. Confirm before sending. For Z-Text pay the exact invoice once using a native wallet, not a tipbot. The private panel updates live. Use /keybridge contact-status to retrieve later.

## Acceptance tests
Send from each VPS stream, Discord native reply, email reply, Z-Text reply and funding submission. Verify source icon, ID, correct routing, deduplication, receipts and deletion of bridge-owned copies. Test denial for another channel and an unapproved account. Test payments/refunds using expendable funds only. Never include secrets, Shamir fragments or wallet signing credentials in the relay.
