import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))
from scripts import rsi


class MediaRules(unittest.TestCase):
    def test_terms(self):
        spec = rsi.load_spec(ROOT / 'specs/ep01-1.yaml')
        term = spec['continuity']['opening']['new_terms'][0]
        term.update(term='TaskFlow', explain=' TASK　flow ')
        self.assertTrue(any('第3段' in e and '占位' in e for e in rsi.validate(spec)[0]))
        term['explain'] = '小任务系统'
        self.assertFalse(any('占位' in e for e in rsi.validate(spec)[0]))

    def test_offsets(self):
        self.assertEqual([rsi.tail_offset(n) for n in (13, 25, 100)], [12, 23, 94])
        for n in (0, -1, 12):
            with self.assertRaises(ValueError):
                rsi.tail_offset(n)

    def test_index(self):
        data = dict(fps=30, segs=[dict(num=i, frames=100) for i in (1, 2)])
        plan = rsi.frame_plan(data)
        self.assertEqual([item['frame'] for item in plan], [50, 94, 150, 194])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for item in plan:
                (root / item['file']).write_bytes(b'test')
            index = rsi.frame_index(data, root)
            (root / plan[-1]['file']).write_bytes(b'changed')
            self.assertNotEqual(index, rsi.frame_index(data, root))
            (root / plan[-1]['file']).unlink()
            with self.assertRaises(FileNotFoundError):
                rsi.frame_index(data, root)

    def test_term_sources(self):
        spec = rsi.load_spec(ROOT / 'specs/ep01-1.yaml')
        errors, warnings = rsi.validate(spec)
        report = '\n'.join(warnings)
        for expected in ('口播 5', '画面 5', '讲义 5', '副标题声明 4',
                         'new_terms 4 缺 login', 'checkpoint 4 缺 login'):
            self.assertIn(expected, report)
        self.assertFalse(any('缺 login' in err for err in errors))

    def test_term_boundary(self):
        seg = dict(narration='open', scene={'rows': [{'label': 'open'}]}, handout='open')
        terms = [{'term': 'open'}]
        self.assertEqual(rsi.term_warnings(seg, terms, 3), [])
        seg['handout'] = 'reopened'
        self.assertIn('讲义 0 缺 open', rsi.term_warnings(seg, terms, 3)[0])


if __name__ == '__main__':
    unittest.main()
