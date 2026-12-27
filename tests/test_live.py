import asyncio, datetime, sys, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"bot"))
import discord
import bot
REF="a"*32

class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.original=(bot.LIVE_SECONDS,bot.LIVE_POLL,bot.LIVE_FAST_POLL,bot.CLOSE_DELAY)
        bot.LIVE_SECONDS=.065
        bot.LIVE_POLL=.005
        bot.LIVE_FAST_POLL=.003
        bot.CLOSE_DELAY=.008
        self.client=SimpleNamespace(live_contacts={},contact_scope=lambda i: True,contact_rpc=AsyncMock())
        self.i=SimpleNamespace(user=SimpleNamespace(id=5),guild_id=6,channel_id=7,expires_at=discord.utils.utcnow()+datetime.timedelta(minutes=15),edit_original_response=AsyncMock(),delete_original_response=AsyncMock())
        self.view=bot.ContactLiveView(self.client,self.i,REF)
        self.client.live_contacts[self.view.key]=self.view
    async def asyncTearDown(self):
        task=self.view.task
        self.view.retire()
        if task: await asyncio.gather(task,return_exceptions=True)
        bot.LIVE_SECONDS,bot.LIVE_POLL,bot.LIVE_FAST_POLL,bot.CLOSE_DELAY=self.original

    async def test_live_transition_one_message_no_duplicate_edit(self):
        initial=dict(ref=REF,state="allocating",method="ztext")
        awaiting=dict(ref=REF,state="awaiting",method="ztext",payment="example",amount=1001)
        confirming=dict(ref=REF,state="confirming",method="ztext",confirmations=1,required=2)
        self.client.contact_rpc.side_effect=[initial,awaiting,awaiting,confirming,confirming]+[confirming]*30
        await self.view.start(self.i,initial)
        await self.view.task
        contents=[c.kwargs["content"] for c in self.i.edit_original_response.await_args_list]
        self.assertEqual(len(contents),4)
        self.assertIn("Preparing payment",contents[0])
        self.assertIn("0.00001001 BTCZ",contents[1])
        self.assertIn("1/2",contents[2])
        self.assertIn("Live paused",contents[3])
        self.assertNotIn("example",contents[3])
        self.assertTrue(all(c.args[1]=="contact_status" and c.kwargs["fresh"] for c in self.client.contact_rpc.await_args_list))

    async def test_access_revocation(self):
        self.client.contact_rpc.side_effect=bot.ContactAccessDenied()
        await self.view.start(self.i,dict(ref=REF,state="allocating"))
        task=self.view.task
        await task
        self.assertEqual(self.i.edit_original_response.await_args.kwargs["content"],"Access denied.")
        self.assertNotIn(self.view.key,self.client.live_contacts)

    async def test_terminal_and_manual_review(self):
        self.assertIn("Do not pay again",bot.contact_text(dict(ref=REF,state="manual-review",method="ztext",received=2000,amount=1001)))
        await self.view.start(self.i,dict(ref=REF,state="expired",method="ztext"))
        self.assertIsNone(self.view.task)
        self.assertIsNone(self.i.edit_original_response.await_args.kwargs["view"])

    async def test_refresh_reuses_panel(self):
        self.client.contact_rpc.return_value=dict(ref=REF,state="sent",method="email")
        self.i.response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock())
        await self.view.start(self.i,dict(ref=REF,state="pending",method="email"))
        old=self.view.task
        await self.view.refresh(self.i)
        self.assertTrue(old.done())
        self.i.response.defer.assert_awaited_once_with(thinking=False)
        self.i.response.send_message.assert_not_awaited()
        self.assertIn("SMTP accepted",self.i.edit_original_response.await_args.kwargs["content"])

    async def test_refund_button_and_compact_amount(self):
        r=dict(ref=REF,state="manual-review",method="ztext",received=100100000000,amount=1001,refund_eligible=True,refund_fee=1000)
        self.view.update_refund(r)
        self.assertIn(self.view.refund_button,self.view.children)
        self.assertIn("1000.99999000 BTCZ",bot.contact_text(r))
        self.view.update_refund(dict(state="refund-requested"))
        self.assertNotIn(self.view.refund_button,self.view.children)
        self.i.user.id=99
        self.i.response=SimpleNamespace(send_message=AsyncMock())
        await self.view.request_refund(self.i)
        self.i.response.send_message.assert_awaited_once_with("Access denied.",ephemeral=True)

    async def test_refund_closes_after_confirmed(self):
        initial=dict(ref=REF,state="refund-broadcasted",method="ztext")
        self.client.contact_rpc.return_value=dict(ref=REF,state="refund-refunded",method="ztext")
        await self.view.start(self.i,initial)
        self.i.delete_original_response.assert_not_awaited()
        await self.view.task
        self.i.delete_original_response.assert_awaited_once()
        self.assertNotIn(self.view.key,self.client.live_contacts)

    async def test_ztext_waits_for_required_outgoing_confirmations(self):
        r=dict(ref=REF,state="sent",method="ztext",required=2,send_confirmations=1,txid="a"*64)
        self.client.contact_rpc.return_value=r
        await self.view.start(self.i,r)
        await asyncio.sleep(.015)
        self.i.delete_original_response.assert_not_awaited()
        self.client.contact_rpc.return_value={**r,"send_confirmations":2}
        await self.view.task
        self.i.delete_original_response.assert_awaited_once()

    async def test_email_already_sent_closes(self):
        await self.view.start(self.i,dict(ref=REF,state="sent",method="email"))
        await self.view.task
        self.i.delete_original_response.assert_awaited_once()

    async def test_manual_review_stays_visible(self):
        r=dict(ref=REF,state="refund-review",method="ztext")
        self.client.contact_rpc.return_value=r
        await self.view.start(self.i,r)
        await self.view.task
        self.i.delete_original_response.assert_not_awaited()

    async def test_replacement_removes_superseded_private_panel(self):
        r=dict(ref=REF,state="manual-review",method="ztext")
        await self.view.start(self.i,r)
        new=SimpleNamespace(**vars(self.i))
        new.edit_original_response=AsyncMock()
        new.delete_original_response=AsyncMock()
        await bot.Bridge.open_contact_live(self.client,new,REF,dict(ref=REF,state="refund-requested",method="ztext"))
        self.i.delete_original_response.assert_awaited_once()
        new.delete_original_response.assert_not_awaited()
        replacement=self.client.live_contacts[self.view.key]
        task=replacement.task
        replacement.retire()
        await asyncio.gather(task,return_exceptions=True)

    async def test_other_user_denied(self):
        self.i.user.id=99
        self.i.response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock())
        await self.view.refresh(self.i)
        self.i.response.send_message.assert_awaited_once_with("Access denied.",ephemeral=True)
        self.client.contact_rpc.assert_not_awaited()

if __name__=="__main__": unittest.main()
