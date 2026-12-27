import os, pathlib, sys, tempfile, types, unittest
from email.message import EmailMessage
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'chat'))
tmp=tempfile.TemporaryDirectory()
os.environ.update(CHAT_DATA=tmp.name+'/data',CHAT_TICKETS=tmp.name+'/tickets',CHAT_SMTP_HOST='smtp.example.test',CHAT_SMTP_FROM='notifications@example.invalid',CHAT_IMAP_HOST='imap.example.test',CHAT_IMAP_USER='reply',CHAT_IMAP_PASSWORD='test-only')
stub=types.ModuleType('identity');stub.HOLDERS={'K1':1,'K2':2};stub.ROOMS=('general','BP','ZF','MG');stub.fingerprint=lambda k,u:'fp-'+u if u in stub.HOLDERS else None;stub.roles=lambda c:{}
sys.modules['identity']=stub
import server as s
class ReplyTest(unittest.TestCase):
 def setUp(self):
  with s.db() as c:
   for table in ('mail_reply_tokens','mail_imports','messages','emergency_contacts'):c.execute('DELETE FROM '+table)
   c.execute("INSERT INTO emergency_contacts(user,email,fp,notify,updated,verified) VALUES('K1','holder@example.test','fp-K1',1,?,1)",(s.now(),))
  with patch.object(s,'deliver_mail') as deliver:
   s.send_emergency(s.smtp_config(),'holder@example.test','K2','K1','notice1','Please reply')
   self.sent=deliver.call_args.args[1]
   self.ref=str(self.sent['Message-ID'])
 def reply(self,body='Bonjour\n\n> original\n> old text',sender='holder@example.test',reference=None,auto=None):
  m=EmailMessage();m['From']=sender;m['To']='notifications@example.invalid';m['In-Reply-To']=reference or self.ref;m['Subject']='Re: emergency'
  if auto:m['Auto-Submitted']=auto
  m.set_content(body);return m.as_bytes()
 def test_publish_and_dedup(self):
  self.assertIn('published in General',self.sent.get_content())
  self.assertEqual(str(self.sent['Reply-To']),'notifications@example.invalid')
  self.assertTrue(s.import_mail_reply(self.reply('Bonjour\nsecret@example.test\n> original')))
  self.assertFalse(s.import_mail_reply(self.reply('Second reply')))
  with s.db() as c:
   row=c.execute('SELECT * FROM messages').fetchone()
   self.assertEqual((row['room'],row['user'],row['body']),('general','K1','Bonjour\n[private email]'))
   self.assertEqual(s.chain_meta(c,row['id']),{'origin':'email','emailAuth':'reply-reference'})
   s.delete_message(c,row['id'])
  self.assertFalse(s.import_mail_reply(self.reply()))
 def test_wrong_from_token_auto_empty_and_rotation(self):
  self.assertFalse(s.import_mail_reply(self.reply(sender='intruder@example.test')))
  self.assertFalse(s.import_mail_reply(self.reply(reference='<btcz.reply.'+'1'*64+'@example.invalid>')))
  self.assertFalse(s.import_mail_reply(self.reply(auto='auto-replied')))
  self.assertFalse(s.import_mail_reply(self.reply('> quoted only')))
  with s.db() as c:c.execute("UPDATE emergency_contacts SET fp='old' WHERE user='K1'")
  self.assertFalse(s.import_mail_reply(self.reply()))
 def test_expiry_and_unverified(self):
  with s.db() as c:c.execute('UPDATE mail_reply_tokens SET expires=0')
  self.assertFalse(s.import_mail_reply(self.reply()))
  with s.db() as c:c.execute("UPDATE emergency_contacts SET verified=0 WHERE user='K1'")
  self.assertIsNone(s.issue_mail_reply('notice2','K1','holder@example.test'))
 def test_no_unsolicited_or_attachment(self):
  m=EmailMessage();m['From']='holder@example.test';m.set_content('hi');self.assertFalse(s.import_mail_reply(m.as_bytes()))
  m['In-Reply-To']=self.ref;m.set_content('<blockquote>old</blockquote>',subtype='html')
  self.assertFalse(s.import_mail_reply(m.as_bytes()))
  m.set_content('<p>Bonjour</p><div class="gmail_quote">old reply</div>',subtype='html')
  self.assertTrue(s.import_mail_reply(m.as_bytes()))
if __name__=='__main__':unittest.main()
