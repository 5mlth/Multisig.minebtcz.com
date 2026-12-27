import ast, pathlib, sqlite3, unittest
source=pathlib.Path(__file__).resolve().parents[1]/'chat/server.py'
tree=ast.parse(source.read_text())
node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='emergency_rate')
ns={}
exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),'exec'),ns)
rate=ns['emergency_rate']
class RateTest(unittest.TestCase):
 def test_windows(self):
  c=sqlite3.connect(':memory:')
  c.execute('CREATE TABLE emergency_outbox(sender,recipient,created)')
  c.executemany('INSERT INTO emergency_outbox VALUES(?,?,?)',[('A','B',1000),('C','B',1200),('D','B',1400),('A','E',1400)])
  self.assertEqual(rate(c,'A','B',1500),{'used':3,'limit':3,'retryAt':4600})
  self.assertEqual(rate(c,'X','E',1500),{'used':1,'limit':3,'retryAt':0})
  self.assertEqual(rate(c,'A','E',1500)['retryAt'],2300)
  self.assertEqual(rate(c,'A','E',2300)['retryAt'],0)
  self.assertEqual(rate(c,'A','B',4600),{'used':2,'limit':3,'retryAt':0})
if __name__=='__main__':unittest.main()
