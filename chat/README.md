# BTCZ Keyholder Chat — v0.4
Independent private communication service for the six existing BTCZ Multisig keyholders. English UI, four rooms, individual identities and live polling (2 seconds), persistent SQLite, emoji picker, native Unicode emoji, replies, reactions, online presence and pinned messages. No external translation or public chat. Funding proposals and voting are not implemented in this chat-only release.

## Install on a test VPS first
1. Extract under /opt so the final directory is /opt/btcz-multisig-chat. The existing V333 project must be installed under /opt/btcz-multisig-docker. Run as root:
   ```sh
   cd /opt/btcz-multisig-chat
   ./install.sh
   ```
2. Add the locations from nginx-chat.conf inside the existing HTTPS server block for multisig.example.invalid. Review conflicts before applying; do not replace the existing server block.
   ```sh
   nginx -t && systemctl reload nginx
   ```
3. Install the SSH bridge:
   ```sh
   ./enable-ssh-menu.sh
   ```
   It checks expected V333 menu anchors, creates a backup and adds option 9 without changing rescue operations. Reapply after a Multisig update that replaces its SSH hub script. If the source layout changed, the script refuses to patch it.
4. Reconnect to the existing Keyholder SSH Jail, select [9] Open Keyholder Chat and open the single-use HTTPS link within two minutes. Do not share that link. A browser session lasts 24 hours; SSH key rotation invalidates matching old sessions. No wallet private key or Shamir fragment is needed.
5. When the Multisig stream membership changes, run `sudo python3 /opt/btcz-multisig-chat/sync-streams.py`. Only the three KEYHOLDERS fields and the six public identity labels from the Multisig KEYHOLDER_MAP are copied, never RPC credentials. The sync validates the existing identity/slot/key-file mapping and rejects incompatible changes. When the Multisig labels change, run the same sync command; profile overrides remain optional. The chat service reads current public key files directly (read-only bind). If a directory inode is replaced during an update, recreate the chat container to refresh the bind mount, preserving data.

## Rules
- General, BP, ZF and MG are accessible by every authenticated keyholder. Stream members are labeled Authorized signer (green); others Observer (purple). Members can edit their display name in the profile menu. Their permanent SSH identity and K1–K6 slot remain visible; names are persistent and cannot duplicate another registered name or reserved keyholder identity. Existing messages display the current nickname without changing their stored author identity. These labels do not grant actual transaction signing authority. All six can discuss and pin/unpin messages.
- Files share **20 GB (20,000,000,000 bytes) total** across rooms; no separate size per file. Files larger than the total capacity cannot fit. One upload at a time, streamed with a 1 MiB buffer. The browser must supply a Content-Length. A minimum 1 GiB of filesystem free space is reserved by default. Download supports single byte ranges. Paste screenshots directly into the message composer (Ctrl+V / Cmd+V) or attach any file. PNG, JPEG, GIF and WebP are displayed inline when recognized by their byte headers and up to 32 MiB; other files and larger images remain downloadable. Inline previews are served only to authenticated users with fixed raster MIME types, no-sniff and sandbox CSP. No SVG or HTML inline previews. Open files only if you trust their contents.
- Unpinned file messages automatically expire after 7 days; cleanup runs every 30 seconds and before each upload. To make room, completed uploads evict the oldest unpinned file messages across all rooms. Text-only messages remain. A replacement is first received completely in a temporary file; sufficient extra physical disk space is therefore needed while the transfer is in progress. The 20 GB quota applies to committed attachments, not staging. An interrupted upload will not trigger quota eviction.
- Pinned messages appear in the expandable always-visible Pinned messages bar at the top of their room, including messages older than the latest 100. Pinned files are exempt from expiration and automatic eviction but count toward shared storage. If pinned files leave too little room, the upload is rejected. Unpinning a file restarts its seven-day countdown.
- Server checks SSH sessions and Origin for modifying requests. A chat session is invalidated if the key fingerprint changes. The bridge only trusts the existing forced-command SSH jail; do not expose issuer scripts through any public shell/HTTP endpoint.
- No Docker socket, wallet data, Shamir fragments, or RPC credentials are mounted. This is server-side storage, not end-to-end encryption; a VPS administrator can read chat content. Never post spending keys, Shamir fragments or SSH private keys.

## Configuration
.env may override CHAT_FILE_TTL_SECONDS (604800), CHAT_ATTACHMENT_QUOTA_BYTES (20000000000), CHAT_MIN_FREE_BYTES (1073741824). After changing, run Docker Compose up -d. Do not remove the chat data directory during Rescue cleanup. Back up data/chat.sqlite with SQLite's backup mechanism and the corresponding attachments while chat writes are stopped if a consistent offline snapshot is desired.

## Validation
```sh
python3 -m unittest discover -s tests -v
node --check public/app.js
bash -n install.sh enable-ssh-menu.sh
```
The server tests use fake local keys and small upload quotas; no real BTCZ wallet or network is involved. Real Docker, Nginx, SSH host integration and visual browser rendering still need test deployment; the local Chromium binary was unavailable. The service does not include formal security audit.

### V335 funding requests
Public form: /chat/request. Private inbox, stream/General routing, Spam and reversible Trash. Votes are advisory and restricted to configured stream keyholders; no wallet operations. See README_V335_FUNDING_REQUESTS.md in the Multisig package. Presence shows elapsed online time or last seen, based on chat heartbeats.

### V336
Delete is available only for each original author's own chat messages, including attachments and pinned messages. Funding request Trash is purged automatically after 30 days; Spam is retained. Existing automatic file retention and quota remain unchanged.

### V337
Emergency contacts are optional, strongly recommended, and private to their owner. A green check indicates successful email-code verification for the current SSH identity; other keyholders see status only. Code delivery is manually requested, and fresh verification is needed after address or SSH key changes. Emergency emails support four presets and a custom message of up to 1000 characters; all sends require manual confirmation. Funding notices require individual manual authorization from any of the six, including from Spam. Only verified, opted-in signers of the associated stream receive a funding email from notifications@example.invalid via the configured SMTP relay. No automatic emails upon public form submission. See smtp.env.example and README_V337_EMERGENCY_EMAIL.md.

## V338 direct messages

Choose Direct Messages to open a private two-person conversation. Six non-empty conversations are allowed across the workspace, with independent 1 GB message/attachment quotas. Access is enforced on the server, including file URLs and pin/reaction mutations. Only participants can access conversation data; this is not end-to-end encryption. Existing shared storage, contact verification, emergency email and funding requests are unchanged. See README_V338_DIRECT_MESSAGES.md.
