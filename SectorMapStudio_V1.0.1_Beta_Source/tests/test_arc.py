import ast, math, unittest
from pathlib import Path
p=Path(__file__).resolve().parents[1]/'SectorMapStudio'/'main.py'
tree=ast.parse(p.read_text()); names={'arc_bearings','arc_auto_step'}; ns={'math':math}; exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names],type_ignores=[]),str(p),'exec'),ns)
class ArcTest(unittest.TestCase):
 def test_fixed(self):
  f=ns['arc_bearings']; self.assertEqual(f(0,90,5),list(range(0,91,5))); self.assertEqual(f(0,12,5),[0,5,10,12]); self.assertEqual(f(350,10,5),[350,355,360,365,370]); self.assertEqual(len(f(0,0,5)),73); self.assertEqual(len(f(0,90,.25)),361)
 def test_auto(self):
  f=ns['arc_auto_step']; self.assertLess(f(100,1),f(20,1)); self.assertLess(f(20,.1),f(20,1)); self.assertTrue(.01<=f(5000,.01)<=5)
 def test_invalid(self):
  for x in [0,-1,float('nan'),float('inf')]:
   with self.assertRaises(ValueError):ns['arc_bearings'](0,90,x)
if __name__=='__main__':unittest.main()
