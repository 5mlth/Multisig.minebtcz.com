"""Run the actual auto_close method without needing Discord or a network."""
import ast,asyncio,datetime,unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock
file=Path(__file__).resolve().parents[1]/'bot/bot.py'
tree=ast.parse(file.read_text())
cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='ContactLiveView')
method=next(n for n in cls.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='auto_close')
now=datetime.datetime.now(datetime.timezone.utc)
sleep=AsyncMock();delete=AsyncMock()
# Mock sleep, preserving asyncio.current_task behavior.
fake=SimpleNamespace(sleep=sleep,current_task=asyncio.current_task)
ns=dict(asyncio=fake,discord=SimpleNamespace(utils=SimpleNamespace(utcnow=lambda:now)),CLOSE_DELAY=870,delete_contact_panel=delete)
exec(compile(ast.Module(body=[method],type_ignores=[]),str(file),'exec'),ns)
class Retention(unittest.IsolatedAsyncioTestCase):
    async def test_full_retention(self):
        sleep.reset_mock();delete.reset_mock()
        v=SimpleNamespace(task=asyncio.current_task(),retire=lambda:None)
        i=SimpleNamespace(expires_at=now+datetime.timedelta(seconds=900))
        await ns['auto_close'](v,i)
        sleep.assert_awaited_once_with(870);delete.assert_awaited_once_with(i)
    async def test_no_early_delete(self):
        sleep.reset_mock();delete.reset_mock()
        v=SimpleNamespace(task=asyncio.current_task(),retire=lambda:None)
        i=SimpleNamespace(expires_at=now+datetime.timedelta(seconds=300))
        await ns['auto_close'](v,i)
        sleep.assert_not_awaited();delete.assert_not_awaited()
if __name__=='__main__':unittest.main()
