"""BTCZ Keyholder Bridge v0.2 — room-only sync, no wallet access."""
import asyncio
import hashlib
import logging
import pathlib
import re
import discord
from discord import app_commands
from policy import Config, ROOMS

LOG = logging.getLogger("btcz")
READY = pathlib.Path("/tmp/discord-ready")
TOKEN = pathlib.Path("/run/secrets/discord_token")
VERSION = "0.3.8"
from link import Relay
PRESETS={
    'urgent':'Please contact the keyholder team as soon as possible.',
    'security':'An urgent security matter requires your attention. Please check the private chat.',
    'signing':'Your participation is requested for an urgent multisig discussion or signature review.',
    'availability':'Please confirm your availability and reconnect with the keyholder team.',
}
CONTACT_MAX_PANELS=32
LIVE_SECONDS=14*60
LIVE_POLL=10
LIVE_FAST_POLL=3
CLOSE_DELAY=14*60+30
LIVE_FINAL={"contact-unavailable","rate-limited","worker-offline","previous-invoice-active","expired","cancelled","failed","skipped"}

def contact_completed(r):
    """Success only: SMTP acceptance, or confirmed outgoing wallet transaction."""
    if r.get("method")=="email":
        return r.get("state")=="sent"
    if r.get("method")!="ztext":
        return False
    if r.get("state")=="refund-refunded":
        return True  # Worker only sets this status after required confirmations.
    required=r.get("required")
    confirmations=r.get("send_confirmations")
    return (r.get("state")=="sent" and type(required) is int and required>0
            and type(confirmations) is int and confirmations>=required
            and bool(r.get("txid")))

async def delete_contact_panel(i):
    """Delete only the bot's own ephemeral original interaction response."""
    try:
        await i.delete_original_response()
    except discord.NotFound:
        pass
    except discord.HTTPException:
        # Expired token / temporary error: leave the panel, never delete channel messages.
        return False
    return True

class ContactAccessDenied(RuntimeError):
    pass

def money(n): return f"{n//100000000}.{n%100000000:08d}"

def contact_text(r, live=True):
    state=r["state"]
    ref=r["ref"]
    labels={
        "allocating":"⏳ Preparing payment address",
        "awaiting":"🟡 Waiting for payment",
        "partial":"🟠 Partial payment",
        "confirming":"🔄 Payment confirmations",
        "dispatching":"🔄 Sending Z-Text",
        "submitted":"🔄 Z-Text submitted",
        "sent":"✅ Sent",
        "pending":"⏳ Email queued",
        "manual-review":"⚠️ Manual review required",
        "expired":"⌛ Invoice expired",
        "unknown":"⏳ Status unavailable",
        "refund-requested":"⏳ Refund requested · awaiting operator approval",
        "refund-approved":"🔄 Refund approved · waiting for confirmed funds",
        "refund-broadcasting":"🔄 Checking refund broadcast",
        "refund-broadcasted":"🔄 Refund sent · awaiting confirmations",
        "refund-refunded":"✅ Refund confirmed",
        "refund-review":"⚠️ Refund requires operator review",
    }
    if state in ("contact-unavailable","rate-limited","worker-offline","previous-invoice-active"):
        return "Contact unavailable: "+state+". No new payment requested."
    out=f"🔒 {labels.get(state,state)}"
    if r.get("method")=="email":
        out+=" · ✉️ "+("reply received" if r.get("replied") else "SMTP accepted, not proof of reading" if state=="sent" else "mail queue status")
    elif r.get("method")=="ztext":
        out+=" · 🛡️"
        if state=="awaiting" and r.get("payment"):
            n=r["amount"]
            out+=f"\nPay exactly **{n//100000000}.{n%100000000:08d} BTCZ** once from your wallet:\n`{r['payment']}`\n⚠️ Use a native BTCZ wallet, not TipBot. Z-Text can send as little as 1 satoshi (0.00000001 BTCZ); pay the exact invoice total without rounding.\nInvoice expires 24h after creation. Never pay twice."
        elif state=="allocating": out+="\nPreparing payment address…"
        elif state=="manual-review": out+="\nDo not pay again. Contact the bridge operator to review this invoice."
        else: out+="\nDo not send another payment."
        if state=="manual-review" and isinstance(r.get("received"),int) and isinstance(r.get("amount"),int):
            got,want=r["received"],r["amount"]
            out+=f"\nRecorded: {got//100000000}.{got%100000000:08d} / {want//100000000}.{want%100000000:08d} BTCZ"
        if r.get("refund_eligible"):
            out+=f"\n💸 Recover funds: **{money(r['received']-r['refund_fee'])} BTCZ** after fee."
        if r.get("refund"):
            rr=r["refund"]
            out+=f"\nReturn: **{money(rr['total']-rr['fee'])} BTCZ** · Fee: {money(rr['fee'])} BTCZ\nTo: `{rr['destination']}`"
            if rr.get("txid"): out+=f"\nRefund TX: `{rr['txid']}`"
            if rr.get("confirmations") is not None: out+=f" · refund confirmations {rr['confirmations']}"
        if r.get("confirmations") is not None: out+=f" · payment confirmations {r['confirmations']}/{r.get('required','?')}"
        if r.get("send_confirmations") is not None: out+=f" · Z-Text confirmations {r['send_confirmations']}"
        if r.get("txid"): out+=f"\nTransaction: `{r['txid']}`"
    elif state=="unknown":
        out+="\nDo not submit again until the status is known."
    out+=f"\n`{ref}` · "+("🟢 Live" if live else "■ Finished")
    return out

class ContactLiveView(discord.ui.View):
    """One ephemeral status panel, read-only refreshes and bounded lifetime."""
    def __init__(self,client,interaction,ref):
        super().__init__(timeout=24*60*60)
        self.client=client
        self.actor=interaction.user.id
        self.scope=(interaction.guild_id,interaction.channel_id)
        self.ref=ref
        self.key=(*self.scope,self.actor,ref)
        self.task=None
        self.panel_interaction=None
        self.lock=asyncio.Lock()
        button=discord.ui.Button(label="Refresh live",style=discord.ButtonStyle.secondary,emoji="🔄")
        button.callback=self.refresh
        self.add_item(button)
        self.quote=None
        self.refund_button=discord.ui.Button(label="Recover funds",style=discord.ButtonStyle.success,emoji="💸")
        self.refund_button.callback=self.request_refund

    def update_refund(self,result):
        self.quote=result if result.get("refund_eligible") else None
        if self.quote and self.refund_button not in self.children:
            self.add_item(self.refund_button)
        elif not self.quote and self.refund_button in self.children:
            self.remove_item(self.refund_button)

    def owns(self,i):
        return i.user.id==self.actor and (i.guild_id,i.channel_id)==self.scope and self.client.contact_scope(i)

    async def request_refund(self,i):
        if not self.owns(i):
            await i.response.send_message("Access denied.",ephemeral=True); return
        parent=self
        class RefundAddress(discord.ui.Modal,title="Recover BTCZ"):
            destination=discord.ui.TextInput(label="Your BTCZ deposit address (t1)",min_length=35,max_length=35,placeholder="t1…")
            async def on_submit(modal,j):
                if not parent.owns(j):
                    await j.response.send_message("Access denied.",ephemeral=True); return
                await j.response.defer(ephemeral=True,thinking=True)
                dest=str(modal.destination).strip()
                if not re.fullmatch(r't1[1-9A-HJ-NP-Za-km-z]{33}',dest):
                    await j.edit_original_response(content="Enter a valid transparent BTCZ (t1) address."); return
                try:
                    r=await parent.client.contact_rpc(j,"contact_status",ref=parent.ref,fresh=True)
                    if not r.get("refund_eligible"): raise ValueError("unavailable")
                    total=r["received"]; fee=r["refund_fee"]
                except Exception:
                    await j.edit_original_response(content="Refund unavailable. Refresh the original invoice."); return
                view=discord.ui.View(timeout=180)
                confirm=discord.ui.Button(label="Request refund",style=discord.ButtonStyle.success)
                cancel=discord.ui.Button(label="Cancel",style=discord.ButtonStyle.secondary)
                busy=False
                async def submit(k):
                    nonlocal busy
                    if not parent.owns(k) or busy:
                        await k.response.send_message("Access denied or already submitted.",ephemeral=True); return
                    busy=True
                    await k.response.defer(thinking=False)
                    view.stop()
                    try:
                        result=await parent.client.contact_rpc(k,"contact_refund",ref=parent.ref,destination=dest,total=total,fresh=True)
                    except Exception:
                        result={"state":"unknown","ref":parent.ref}
                    await parent.client.open_contact_live(k,parent.ref,result)
                async def stop(k):
                    nonlocal busy
                    if not parent.owns(k) or busy:
                        await k.response.send_message("Access denied or already submitted.",ephemeral=True); return
                    busy=True
                    await k.response.edit_message(content="Refund request cancelled.",view=None); view.stop()
                    await delete_contact_panel(k)
                confirm.callback=submit; cancel.callback=stop
                view.add_item(confirm); view.add_item(cancel)
                await j.edit_original_response(content=f"🔒 **Recover BTCZ**\nReceived: {money(total)} BTCZ · Fee: {money(fee)} BTCZ\n**Return: {money(total-fee)} BTCZ**\nTo: `{dest}`\nThe original Z-Text will not be sent. Operator approval and confirmed funds are required. Verify this is your BTCZ deposit address.",view=view,allowed_mentions=discord.AllowedMentions.none())
        await i.response.send_modal(RefundAddress())

    async def auto_close(self,i):
        try:
            # Retain completed status for ~15 minutes. If that would run past
            # the interaction token's validity, leave the private result visible.
            remaining=(i.expires_at-discord.utils.utcnow()).total_seconds()-15
            if remaining<CLOSE_DELAY:
                return
            await asyncio.sleep(CLOSE_DELAY)
            await delete_contact_panel(i)
        finally:
            if self.task is asyncio.current_task():
                self.task=None
                self.retire()

    async def on_timeout(self):
        self.retire()

    def retire(self):
        if self.task and not self.task.done(): self.task.cancel()
        self.stop()
        if self.client.live_contacts.get(self.key) is self:
            self.client.live_contacts.pop(self.key,None)

    async def refresh(self,i):
        if i.user.id!=self.actor or (i.guild_id,i.channel_id)!=self.scope or not self.client.contact_scope(i):
            await i.response.send_message("Access denied.",ephemeral=True); return
        # Component deferred update edits the same ephemeral message.
        await i.response.defer(thinking=False)
        async with self.lock:
            if self.is_finished(): return
            await self.start(i)

    async def start(self,i,initial=None):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task,return_exceptions=True)
        try:
            # Test allowlist or official role is revalidated for every fresh status read.
            if initial is None:
                initial=await self.client.contact_rpc(i,"contact_status",ref=self.ref,fresh=True)
            self.update_refund(initial)
            success=contact_completed(initial)
            terminal=initial["state"] in LIVE_FINAL or success
            content=contact_text(initial,not terminal)
            if success: content+="\n✓ Status retained for about 15 minutes when possible. If it stays open, dismiss it manually."
            await i.edit_original_response(content=content,view=None if terminal else self,
                                           allowed_mentions=discord.AllowedMentions.none())
            self.panel_interaction=i
            if success:
                self.task=asyncio.create_task(self.auto_close(i))
                return True
            if terminal: self.retire(); return True
        except ContactAccessDenied:
            await i.edit_original_response(content="Access denied.",view=None)
            self.retire(); return False
        except (discord.NotFound,discord.Forbidden):
            self.retire(); return False
        except Exception:
            initial={"state":"unknown","ref":self.ref}
            self.update_refund(initial)
            try:
                await i.edit_original_response(content=contact_text(initial),view=self,
                                               allowed_mentions=discord.AllowedMentions.none())
                self.panel_interaction=i
            except discord.HTTPException:
                self.retire(); return False
        self.task=asyncio.create_task(self.poll(i,initial))
        return True

    async def poll(self,i,result):
        clock=asyncio.get_running_loop()
        remaining=(i.expires_at-discord.utils.utcnow()).total_seconds()-30
        deadline=clock.time()+min(LIVE_SECONDS,max(0,remaining))
        prior=contact_text(result)
        try:
            while clock.time()<deadline:
                delay=LIVE_FAST_POLL if result["state"]=="allocating" else LIVE_POLL
                await asyncio.sleep(min(delay,max(0,deadline-clock.time())))
                if clock.time()>=deadline: break
                try:
                    result=await self.client.contact_rpc(i,"contact_status",ref=self.ref,fresh=True)
                except ContactAccessDenied:
                    await i.edit_original_response(content="Access denied.",view=None)
                    # Don't cancel the current task from inside itself.
                    self.task=None; self.retire(); return
                except Exception:
                    result={"state":"unknown","ref":self.ref}
                self.update_refund(result)
                success=contact_completed(result)
                terminal=result["state"] in LIVE_FINAL or success
                content=contact_text(result,not terminal)
                if success: content+="\n✓ Status retained for about 15 minutes when possible. If it stays open, dismiss it manually."
                if content!=prior or terminal:
                    await i.edit_original_response(content=content,view=None if terminal else self,
                                                   allowed_mentions=discord.AllowedMentions.none())
                    prior=content
                if success:
                    await self.auto_close(i)
                    return
                if terminal:
                    self.task=None; self.retire(); return
            # Keep button usable with a new interaction token, if the message still exists.
            # Remove stale payment information when auto-follow stops.
            self.update_refund({})
            await i.edit_original_response(content=f"🔒 `{self.ref}` · ⏸ Live paused. Refresh live before paying.",
                                           view=self,allowed_mentions=discord.AllowedMentions.none())
        except (discord.NotFound,discord.Forbidden):
            self.task=None; self.retire()
        except discord.HTTPException:
            # Transient Discord failure: button or fallback command can resume.
            pass


class PrivateTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        cfg = self.client.cfg
        if interaction.command and interaction.command.name in ("contact","contact-status"):
            if self.client.contact_scope(interaction): return True
            await interaction.response.send_message("Contact access denied.",ephemeral=True)
            return False
        if cfg.allows(interaction.guild_id, interaction.channel_id, interaction.user.id) or (interaction.guild_id==cfg.guild_id and interaction.user.id in cfg.user_ids and interaction.channel_id in self.client.relay.mapping.values()):
            return True
        await interaction.response.send_message("Access denied. Use the approved keyholder channel.", ephemeral=True)
        return False

    async def on_error(self, interaction, error):
        LOG.warning("Command failed: %s", type(error).__name__)
        if not interaction.response.is_done():
            await interaction.response.send_message("Command unavailable. Check bridge logs.", ephemeral=True)

class Bridge(discord.Client):
    def __init__(self, cfg):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.message_content = True
        super().__init__(intents=intents, max_messages=None,
                         member_cache_flags=discord.MemberCacheFlags.none(),
                         allowed_mentions=discord.AllowedMentions.none())
        self.cfg = cfg
        self.relay = Relay(self)
        self.relay_task = None
        self.tree = PrivateTree(self)
        self.synced = False
        self.gateway_connected = False
        self.heartbeat_task = None
        self.live_contacts={}
        self.register_commands()

    def contact_scope(self,interaction):
        try:
            c=self.relay.load()
            scope=(interaction.guild_id,interaction.channel_id)
            if not c or scope!=(c["guild"],c["rooms"]["general"]): return None
            if not isinstance(interaction.user,discord.Member) or interaction.user.bot: return None
            if interaction.user.id in c["users"] and c.get("contact_role") in c["roles"] and any(r.id==c["contact_role"] for r in interaction.user.roles): return c
        except (ValueError,KeyError,OSError): pass
        return None

    async def contact_rpc(self,interaction,op,*,fresh=False,**kwargs):
        c=self.contact_scope(interaction)
        if not c: raise ContactAccessDenied("contact access")
        if fresh:
            # Do not rely on role membership captured in an old interaction.
            try: member=await interaction.guild.fetch_member(interaction.user.id)
            except (discord.NotFound,discord.Forbidden): raise ContactAccessDenied("contact access") from None
            if not any(r.id==c["contact_role"] for r in member.roles): raise ContactAccessDenied("contact access")
        await self.relay.channel(c,"general")
        return await self.relay.rpc(c,op,"general",author=interaction.user.id,role=c["contact_role"],**kwargs)

    async def open_contact_live(self,interaction,ref,result=None):
        view=ContactLiveView(self,interaction,ref)
        old=self.live_contacts.get(view.key)
        if old:
            old.retire()
        elif len(self.live_contacts)>=CONTACT_MAX_PANELS:
            next(iter(self.live_contacts.values())).retire()
        self.live_contacts[view.key]=view
        displayed=await view.start(interaction,result)
        # A new status command or refund confirmation is a new ephemeral message.
        # Remove the superseded panel once the replacement has been displayed.
        if displayed and old and old.panel_interaction is not None:
            await delete_contact_panel(old.panel_interaction)

    def register_commands(self):
        group = app_commands.Group(name="keybridge", description="BitcoinZ Keyholder Bridge")
        services = app_commands.Group(name="services", description="Bridge diagnostics")
        rooms = app_commands.Group(name="rooms", description="Keyholder chat rooms")

        @group.command(name="help", description="List available bridge commands")
        async def help_cmd(interaction: discord.Interaction):
            await interaction.response.send_message(
                "**BTCZ Keyholder Bridge** • Rooms\n"
                "/keybridge services status — Gateway status\n"
                "/keybridge rooms list — Room bindings\n"
                "Normal messages → General; Discord replies → original room.\n"
                "/keybridge reply — Choose General, BP, ZF or MG\n"
                "/keybridge ack — Confirm reading by its #ID (✓ = stored, not read).\n"
                "/keybridge contact — Send a private Email or Z-Text notice.\n"
                "Email and Z-Text room imports relayed; no direct wallet access.",
                ephemeral=True)

        @group.command(name="reply", description="Send a reply to one VPS room")
        @app_commands.describe(room="Choose the VPS room", message="Your message")
        @app_commands.choices(room=[
            app_commands.Choice(name="General",value="general"),
            app_commands.Choice(name="BP · BitcoinZ Project",value="BP"),
            app_commands.Choice(name="ZF · Z Foundation",value="ZF"),
            app_commands.Choice(name="MG · Marketing",value="MG"),
        ])
        @app_commands.checks.cooldown(5, 10.0, key=lambda i: (i.guild_id,i.user.id))
        async def reply_cmd(interaction: discord.Interaction, room: app_commands.Choice[str], message: app_commands.Range[str,1,2000]):
            if not message.strip():
                await interaction.response.send_message("Enter a message.",ephemeral=True); return
            await interaction.response.defer(ephemeral=True,thinking=True)
            try:
                mid=await self.relay.reply(interaction,room.value,message)
            except Exception as exc:
                LOG.warning("Reply failed: %s",type(exc).__name__)
                await interaction.followup.send("Delivery not confirmed. Check bridge status before retrying.",ephemeral=True); return
            await interaction.followup.send(f"Delivered to **{room.name}** · VPS message #{mid}.",ephemeral=True)

        @group.command(name="contact", description="Send a private emergency notice to one keyholder")
        @app_commands.describe(keyholder="Choose a keyholder slot",method="Email or Z-Text",preset="Message type")
        @app_commands.choices(keyholder=[app_commands.Choice(name=f"K{n}",value=n) for n in range(1,7)],
                              method=[app_commands.Choice(name="Email ✉️",value="email"),app_commands.Choice(name="Z-Text 🛡️",value="ztext")],
                              preset=[app_commands.Choice(name=p.title(),value=p) for p in (*PRESETS,"custom")])
        async def contact_cmd(interaction: discord.Interaction,keyholder: app_commands.Choice[int],method: app_commands.Choice[str],preset: app_commands.Choice[str]):
            actor=interaction.user.id
            slot=keyholder.value
            kind=method.value
            p=preset.value
            limit=280 if kind=="ztext" else 1000
            async def preview(i,body):
                if not self.contact_scope(i) or i.user.id!=actor:
                    await i.response.send_message("Access denied.",ephemeral=True); return
                body=body.strip()
                if not body or (len(body.encode("utf-8")) if kind=="ztext" else len(body))>limit:
                    await i.response.send_message(f"Message must be 1–{limit} "+("UTF-8 bytes." if kind=="ztext" else "characters."),ephemeral=True); return
                view=discord.ui.View(timeout=180)
                confirm=discord.ui.Button(label="Confirm",style=discord.ButtonStyle.success)
                cancel=discord.ui.Button(label="Cancel",style=discord.ButtonStyle.secondary)
                busy=False
                async def submit(j):
                    nonlocal busy
                    if j.user.id!=actor or not self.contact_scope(j):
                        await j.response.send_message("Access denied.",ephemeral=True); return
                    if busy:
                        await j.response.send_message("Already submitted.",ephemeral=True); return
                    busy=True
                    await j.response.defer(thinking=False)
                    view.stop()
                    ref=hashlib.sha256(f"discord-contact:{j.guild_id}:{j.channel_id}:{j.id}".encode()).hexdigest()[:32]
                    try:
                        result=await self.contact_rpc(j,"contact_send",id=j.id,slot=slot,method=kind,preset=p,body=body)
                    except ContactAccessDenied:
                        await j.edit_original_response(content="Access denied.",view=None); return
                    except Exception:
                        # Submission may have succeeded: read only, never resubmit.
                        result={"state":"unknown","ref":ref}
                    await self.open_contact_live(j,ref,result)
                async def stop(j):
                    nonlocal busy
                    if j.user.id!=actor or not self.contact_scope(j):
                        await j.response.send_message("Access denied.",ephemeral=True); return
                    if busy:
                        await j.response.send_message("Already submitted.",ephemeral=True); return
                    busy=True
                    await j.response.edit_message(content="Cancelled.",view=None); view.stop()
                    await delete_contact_panel(j)
                confirm.callback=submit; cancel.callback=stop
                view.add_item(confirm); view.add_item(cancel)
                text=f"🔒 K{slot} · {method.name}\n{discord.utils.escape_markdown(body)}\n"
                text+=("A payment invoice will be generated; pay the exact amount once using a native BTCZ wallet, not TipBot. " if kind=="ztext" else "Email will be queued after confirmation. ")
                text+="Only you see this response; Discord still processes the message. Do not include secrets."
                await i.response.send_message(text,view=view,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
            if p=="custom":
                class Custom(discord.ui.Modal,title="Emergency contact"):
                    message=discord.ui.TextInput(label="Message",style=discord.TextStyle.paragraph,max_length=limit)
                    async def on_submit(modal,i):
                        await preview(i,str(modal.message))
                await interaction.response.send_modal(Custom())
            else: await preview(interaction,PRESETS[p])

        @group.command(name="contact-status",description="Check your private contact reference or payment")
        async def contact_status(interaction:discord.Interaction,reference:str):
            await interaction.response.defer(ephemeral=True,thinking=True)
            ref=reference.strip().lower()
            if len(ref)!=32 or any(ch not in "0123456789abcdef" for ch in ref):
                await interaction.edit_original_response(content="Invalid reference."); return
            await self.open_contact_live(interaction,ref)

        @group.command(name="ack", description="Confirm reading a relayed VPS message")
        @app_commands.describe(room="Message room", message_id="VPS message number shown after the checkmark")
        @app_commands.choices(room=[app_commands.Choice(name=n,value=v) for n,v in (("General","general"),("BP","BP"),("ZF","ZF"),("MG","MG"))])
        @app_commands.checks.cooldown(5,10.0,key=lambda i:(i.guild_id,i.user.id))
        async def ack_cmd(interaction: discord.Interaction,room:app_commands.Choice[str],message_id:str):
            await interaction.response.defer(ephemeral=True,thinking=True)
            try:
                if not message_id.isascii() or not message_id.isdecimal() or len(message_id)>18: raise ValueError("id")
                result=await self.relay.read_ack(interaction,room.value,int(message_id))
            except Exception:
                await interaction.followup.send("Read receipt not confirmed. Check room, message ID and access.",ephemeral=True); return
            await interaction.followup.send(f"✓ Read receipt saved on VPS for #{result['id']}.",ephemeral=True)

        @services.command(name="status", description="Show current Discord bridge status")
        async def status_cmd(interaction: discord.Interaction):
            ready = self.gateway_connected and self.is_ready() and not self.is_closed()
            latency = self.latency * 1000
            latency_text = f"{latency:.0f} ms" if 0 <= latency < float("inf") else "unknown"
            await interaction.response.send_message(
                f"**Bridge v{VERSION}**\nDiscord Gateway: {'connected' if ready else 'not ready'}"
                f"\nLatency: {latency_text}\nChat sync: {self.relay.status}\n"
                "Email / Z-Text: shared-room relay (if enabled)\nMultisig: not connected\nMode: single private channel · native text/replies",
                ephemeral=True)

        @rooms.command(name="list", description="List room bindings")
        async def rooms_cmd(interaction: discord.Interaction):
            await interaction.response.send_message(
                "**Room bindings** · "+self.relay.status+"\n" + "\n".join(f"• {r}: "+(f"<#{self.relay.mapping[r]}>" if r in self.relay.mapping else "not linked") for r in ("general","BP","ZF","MG")),
                ephemeral=True)

        group.add_command(services)
        group.add_command(rooms)
        if self.cfg.configured:
            self.tree.add_command(group, guild=discord.Object(id=self.cfg.guild_id))

    async def setup_hook(self):
        info = await self.application_info()
        if info.id != self.cfg.application_id:
            raise RuntimeError("Wrong Discord application configured")
        if self.cfg.configured:
            try:
                # This app owns its commands in the explicitly approved guild.
                cmds = await self.tree.sync(guild=discord.Object(id=self.cfg.guild_id))
                self.synced = True
                LOG.info("Guild commands registered: %d", len(cmds))
            except discord.HTTPException as exc:
                LOG.warning("Guild command registration failed (HTTP %s); verify bot is installed then restart", exc.status)
        else:
            LOG.info("Gateway-only mode. No slash commands or message forwarding until configured.")
        self.heartbeat_task = asyncio.create_task(self.heartbeat())
        self.relay_task = asyncio.create_task(self.relay.run())

    async def heartbeat(self):
        while not self.is_closed():
            if self.gateway_connected and self.is_ready() and (self.synced or not self.cfg.configured):
                READY.touch()
            else:
                READY.unlink(missing_ok=True)
            await asyncio.sleep(10)

    async def on_message(self, message):
        # No messages from other channels, DMs, bot accounts or webhooks.
        if message.guild is None or message.guild.id != self.cfg.guild_id or message.channel.id not in self.cfg.channel_ids or message.author.bot or message.webhook_id:
            return
        await self.relay.inbound(message)

    async def on_raw_message_delete(self,payload):
        await self.relay.source_deleted(payload,[payload.message_id])

    async def on_raw_bulk_message_delete(self,payload):
        await self.relay.source_deleted(payload,payload.message_ids)

    async def on_ready(self):
        self.gateway_connected = True
        LOG.info("DISCORD CONNECTED | app=%s | v%s | chat sync configured separately | commands=%s",
                 self.cfg.application_id, VERSION, "ready" if self.synced else "disabled/not registered")

    async def on_resumed(self):
        self.gateway_connected = True
        LOG.info("Discord Gateway resumed")

    async def on_disconnect(self):
        self.gateway_connected = False
        READY.unlink(missing_ok=True)
        LOG.warning("Discord Gateway disconnected; reconnecting")

    async def close(self):
        for view in list(self.live_contacts.values()): view.retire()
        if self.relay_task: self.relay_task.cancel()
        if self.heartbeat_task:
            self.heartbeat_task.cancel()
        READY.unlink(missing_ok=True)
        await super().close()

def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("discord").setLevel(logging.WARNING)
    READY.unlink(missing_ok=True)
    try:
        cfg = Config.read()
        token = TOKEN.read_text().strip()
        if not token or any(ch.isspace() for ch in token):
            raise ValueError("Invalid or empty token file")
        Bridge(cfg).run(token, log_handler=None)
    except Exception as exc:
        # Never echo exceptions that could contain credentials or message content.
        LOG.error("Bridge startup failed (%s). Check local configuration and token.", type(exc).__name__)
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
