import asyncio
import json
import datetime
import pathlib
import logging
import re
import discord

DIRECTORY = pathlib.Path("/run/chat-link")
ROOMS = ("general","BP","ZF","MG")
COLORS={"VPS":0xC69B44,"Discord":0x818CF8,"Email":0xE5A84B,"Z-Text":0x38B981}
ICONS={"VPS":"🖥️","Discord":"🎮","Email":"✉️","Z-Text":"🛡️","System":"📋"}

def receipt_marker(c,m):
    # Keep binding generation for retry deduplication; #ID is the ack argument.
    return f" · ✓ `#{m['id']} · {c['generation'][:8]}`"

def units(text):
    return len(text.encode("utf-16-le"))//2

def portion(text,limit):
    n=0
    for i,ch in enumerate(text):
        n+=2 if ord(ch)>0xffff else 1
        if n>limit: return text[:i],text[i:]
    return text,""

def message_parts(c,room,m):
    body=m["body"]
    author=m["author"][:64]
    if m["origin"]=="Discord" and body.startswith("[") and "] " in body:
        author,body=body[1:].split("] ",1)
        author=author[:64]+" ("+m["author"].removeprefix("discord:")+")"
    author=discord.utils.escape_markdown(" ".join(author.split()))
    prefix=f"**[{room.upper()}]** · {ICONS.get(m['origin'],'🖥️')} **{author}** · "
    # Escape Markdown so user text cannot hide the receipt or fabricate the markup.
    body=discord.utils.escape_markdown(body)
    detail=discord.utils.escape_markdown(" ".join(m.get("detail","").split()))
    suffix=(" · "+detail if detail else "")+receipt_marker(c,m)
    return prefix,body,suffix

def compact_embeds(c,room,m):
    prefix,body,suffix=message_parts(c,room,m)
    first,rest=portion(body,4096-units(prefix)-units(suffix))
    color=COLORS.get(m["origin"],0xC69B44)
    if not rest:
        return [discord.Embed(description=prefix+first+suffix,color=color)]
    # Preserve long text across two bounded embeds; the receipt stays at the end.
    notice=" … [Truncated; full message in VPS chat]"
    capacity=min(4096-units(suffix),6000-units(prefix+first+suffix))
    last,extra=portion(rest,capacity)
    if extra: last,_=portion(rest,capacity-units(notice)); last+=notice
    return [discord.Embed(description=prefix+first,color=color),
            discord.Embed(description=last+suffix,color=color)]

def has_receipt(message):
    return bool(re.search(r" · ✓ `#[0-9]+ · [0-9a-f]{8}`$",message.content or "") or
                any(re.search(r" · ✓ `#[0-9]+ · [0-9a-f]{8}`$",(e.description or "")) or
                    (e.footer.text or "").startswith("BTCZ:") for e in message.embeds))

def relay_reference(c,message):
    if message.embeds:
        first,last=message.embeds[0],message.embeds[-1]
        head=first.title or first.description or ""
        tail=last.description or ""
        legacy=re.fullmatch(r"BTCZ:([0-9a-f]{8}):([0-9]+)",last.footer.text or "")
    else:
        head=tail=message.content or ""
        legacy=None
    prefix=re.match(r"^(?:\*\*)?\[(GENERAL|BP|ZF|MG)\](?:\*\*)? · ",head)
    suffix=re.search(r" · ✓ `#([0-9]+) · ([0-9a-f]{8})`$",tail)
    if not prefix or (not suffix and not legacy): return None
    mid,gen=(suffix.group(1),suffix.group(2)) if suffix else (legacy.group(2),legacy.group(1))
    if gen!=c["generation"][:8] or not 0<int(mid)<2**63: return None
    room=prefix.group(1)
    return ("general" if room=="GENERAL" else room,int(mid))

class Relay:
    def __init__(self, client):
        self.client=client
        self.status="disabled"
        self.mapping={}
        self.wake=asyncio.Event()
        self.inbound_lock=asyncio.Lock()
        self.backfilled=None
        self.native_cursor=0
        self.next_reconcile=0

    def load(self):
        try:
            c=json.loads((DIRECTORY/"config.json").read_text())
            if c.get("enabled") is not True: return None
            cfg=self.client.cfg
            if c.get("mode")!="single-channel" or c["guild"]!=cfg.guild_id or set(c["rooms"])!=set(ROOMS) or len(set(c["rooms"].values()))!=1 or not set(c["rooms"].values())<=cfg.channel_ids or not set(c["users"])<=cfg.user_ids:
                raise ValueError("mismatch")
            return c
        except FileNotFoundError: return None

    async def rpc(self,c,op,room=None,**kw):
        req=dict(op=op,generation=c["generation"],**kw)
        if room: req.update(room=room,channel=c["rooms"][room],guild=c["guild"])
        async with asyncio.timeout(8):
            r,w=await asyncio.open_unix_connection(str(DIRECTORY/"chat.sock"),limit=131072)
            try:
                w.write(json.dumps(req,ensure_ascii=False).encode()+b"\n"); await w.drain()
                res=json.loads(await r.readline())
                if "error" in res: raise RuntimeError("chat unavailable")
                return res
            finally:
                w.close(); await w.wait_closed()

    async def channel(self,c,room):
        # Fetch fresh permissions, never accept open channels; existing Discord role settings govern readers.
        ch=await self.client.fetch_channel(c["rooms"][room])
        if not isinstance(ch,discord.TextChannel) or ch.guild.id!=c["guild"]:
            raise RuntimeError("wrong channel")
        if ch.overwrites_for(ch.guild.default_role).view_channel is not False:
            raise RuntimeError("channel not private")
        for target,ow in ch.overwrites.items():
            if ow.view_channel is True:
                if isinstance(target,discord.Role) or (isinstance(target,discord.Object) and target.type is discord.Role):
                    if target.id not in c["roles"]: raise RuntimeError("unapproved viewer role")
                    continue
                if target.id not in set(c["users"])|{self.client.user.id}:
                    raise RuntimeError("other viewer")
        if ch.guild.me is None: raise RuntimeError("bot member unavailable")
        p=ch.permissions_for(ch.guild.me)
        if not (p.view_channel and p.send_messages and p.read_message_history and p.embed_links):
            raise RuntimeError("missing permission")
        return ch

    async def inbound(self,message):
        # Every human sender in the explicitly bound private channel can relay text.
        # Slash commands retain their existing separate allowlist.
        if message.type not in (discord.MessageType.default,discord.MessageType.reply):
            return
        if message.guild is None or message.author.bot or message.webhook_id or not message.content.strip():
            return
        try:
            c=self.load()
            if not c or message.guild.id!=c["guild"] or message.channel.id!=c["rooms"]["general"]:
                return
            if discord.utils.snowflake_time(message.id).timestamp()*1000 < c["since"]:
                return
            async with self.inbound_lock:
                ch=await self.channel(c,"general")
                room="general"; args={}
                ref=message.reference
                if message.type==discord.MessageType.reply and ref:
                    if not ref.message_id or ref.channel_id!=ch.id or (ref.guild_id is not None and ref.guild_id!=c["guild"]):
                        raise RuntimeError("invalid reference")
                    try:
                        target=await ch.fetch_message(ref.message_id)
                    except discord.NotFound:
                        # A deleted Discord original can still have a stored VPS mapping.
                        args=dict(target_source=ref.message_id,require_target=True)
                    else:
                        if target.author.id==self.client.user.id and not target.webhook_id:
                            found=relay_reference(c,target)
                            if found:
                                room,mid=found
                                args=dict(target=mid)
                            else:
                                # A reply to a bot status message is ordinary General text.
                                # An incompatible receipt must never be sent to the wrong room.
                                if has_receipt(target): raise RuntimeError("old binding receipt")
                        else:
                            args=dict(target_source=ref.message_id)
                result=await self.rpc(c,"native",room,id=message.id,author=message.author.id,name=message.author.display_name,body=message.content,**args)
                self.wake.set()
            await self.receipt(message,"✅")
        except Exception as exc:
            logging.getLogger("btcz").warning("Native delivery not confirmed (%s)",type(exc).__name__)
            await self.receipt(message,"⚠️")

    async def receipt(self,message,emoji):
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException:
            logging.getLogger("btcz").warning("Could not add receipt reaction; verify Add Reactions permission")

    async def reply(self,interaction,room,body):
        c=self.load()
        if not c or interaction.user.bot or room not in ROOMS or interaction.guild_id!=c["guild"] or interaction.channel_id!=c["rooms"][room] or interaction.user.id not in c["users"]:
            raise ValueError("not authorized for binding")
        await self.channel(c,room)
        result=await self.rpc(c,"reply",room,id=interaction.id,author=interaction.user.id,name=interaction.user.name,body=body)
        self.wake.set()
        return result["id"]

    async def read_ack(self,interaction,room,mid):
        c=self.load()
        if not c or interaction.user.bot or room not in ROOMS or interaction.guild_id!=c["guild"] or interaction.channel_id!=c["rooms"][room] or interaction.user.id not in c["users"]:
            raise ValueError("not authorized for binding")
        await self.channel(c,room)
        return await self.rpc(c,"read",room,id=mid,author=interaction.user.id)

    async def source_deleted(self,payload,ids):
        try:
            c=self.load()
            if not c or payload.guild_id!=c["guild"] or payload.channel_id!=c["rooms"]["general"]: return
            async with self.inbound_lock:
                await self.channel(c,"general")
                for did in ids:
                    await self.rpc(c,"native_delete","general",id=did)
                self.wake.set()
        except Exception as exc:
            logging.getLogger("btcz").warning("Source deletion not confirmed (%s)",type(exc).__name__)

    def own_reference(self,c,msg):
        if msg.author.id!=self.client.user.id or msg.webhook_id: return None
        return relay_reference(c,msg)

    async def register_recent(self,c,ch):
        if self.backfilled==c["generation"]: return
        items=[]; sources=[]
        async for old in ch.history(limit=200):
            found=self.own_reference(c,old)
            if found: items.append([*found,old.id])
            elif not old.author.bot and not old.webhook_id: sources.append(old.id)
        if items: await self.rpc(c,"replica_register","general",items=items)
        if sources: await self.rpc(c,"native_register","general",ids=sources)
        self.backfilled=c["generation"]
        self.native_cursor=0

    async def sync_deletes(self,c,ch):
        for item in (await self.rpc(c,"delete_pull","general"))["items"]:
            room,mid,did=item["room"],item["message"],int(item["discord_id"])
            try:
                old=await ch.fetch_message(did)
                if self.own_reference(c,old)!=(room,mid):
                    logging.getLogger("btcz").warning("Replica identity mismatch; not deleted")
                    continue
                await old.delete()
            except discord.NotFound:
                pass
            await self.rpc(c,"delete_ack",room,id=mid,discord_id=did)

    async def reconcile_native(self,c,ch):
        if asyncio.get_running_loop().time()<self.next_reconcile: return
        self.next_reconcile=asyncio.get_running_loop().time()+60
        items=(await self.rpc(c,"native_sources","general",after=self.native_cursor))["items"]
        async with self.inbound_lock:
            for item in items:
                did=int(item["source"])
                try: await ch.fetch_message(did)
                except discord.NotFound:
                    await self.rpc(c,"native_delete","general",id=did,reconcile=True)
                self.native_cursor=item["message"]
        if len(items)<5: self.native_cursor=0

    async def outgoing(self,c,room,ch=None):
        response=await self.rpc(c,"pull",room)
        m=response["message"]
        if not m:
            if response.get("deleted_pending") is not None:
                if ch is None: ch=await self.channel(c,room)
                mid=response["deleted_pending"]
                after=datetime.datetime.fromtimestamp(response["attempt"]-5,datetime.timezone.utc)
                items=[]; count=0
                async for old in ch.history(limit=201,after=after,oldest_first=True):
                    count+=1
                    if self.own_reference(c,old)==(room,mid): items.append([room,mid,old.id])
                if items: await self.rpc(c,"replica_register",room,items=items[:200])
                if count>=201: raise RuntimeError("uncertain deleted pending delivery")
                await self.rpc(c,"ack",room,id=mid)
            return
        if ch is None: ch=await self.channel(c,room)
        marker=f"BTCZ:{c['generation'][:8]}:{m['id']}"
        # Existing chat permits 5000 chars. Use one bounded embed to keep the full text.
        # Discord embed description limit is 4096: split into two embeds if necessary.
        if response["retry"]:
            after=datetime.datetime.fromtimestamp(response["attempt"]-5,datetime.timezone.utc)
            count=0
            async for old in ch.history(limit=201,after=after,oldest_first=True):
                count+=1
                if self.own_reference(c,old)==(room,m["id"]):
                    await self.rpc(c,"ack",room,id=m["id"],discord_id=old.id); return
            if count>=201:
                raise RuntimeError("uncertain delivery; inspect history")
        content="".join(message_parts(c,room,m))
        options=dict(nonce=str(m["id"]),allowed_mentions=discord.AllowedMentions.none(),silent=True)
        if units(content)<=2000:
            # Real Discord message content, not an embed; prevent automatic link cards.
            sent=await ch.send(content=content,suppress_embeds=True,**options)
        else:
            # Unusually long messages retain the previous bounded embed fallback.
            sent=await ch.send(embeds=compact_embeds(c,room,m),**options)
        await self.rpc(c,"ack",room,id=m["id"],discord_id=sent.id)

    async def run(self):
        await self.client.wait_until_ready()
        while not self.client.is_closed():
            try:
                c=self.load()
                if not c: self.status="disabled"; self.mapping={}
                elif not self.client.is_ready(): self.status="gateway unavailable"
                else:
                    self.mapping=c["rooms"]
                    # One channel for every room. Gateway events only; no inbound history polling.
                    ch=await self.channel(c,"general")
                    self.wake.clear()
                    await self.register_recent(c,ch)
                    await self.sync_deletes(c,ch)
                    await self.reconcile_native(c,ch)
                    for room in ROOMS:
                        await self.outgoing(c,room,ch)
                    if self.status!="connected":
                        import logging
                        logging.getLogger("btcz").info("Room sync connected: 4 rooms → 1 private channel")
                    self.status="connected"; self.last_error=None
            except Exception as exc:
                self.status="paused ("+(str(exc) if type(exc) is RuntimeError else type(exc).__name__)+")"
                # No message content or secrets in logs.
                if getattr(self,"last_error",None)!=self.status:
                    import logging
                    logging.getLogger("btcz").warning("Sync %s",self.status)
                    self.last_error=self.status
            try: await asyncio.wait_for(self.wake.wait(),timeout=5)
            except asyncio.TimeoutError: pass
