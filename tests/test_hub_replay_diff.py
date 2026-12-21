import tempfile
import unittest
from pathlib import Path
from benchvision_dump.hub.replay_diff import compare

class ReplayDiff(unittest.TestCase):
    def test_records(self):
        with tempfile.TemporaryDirectory() as directory:
            paths=[]
            for i in range(3):
                p=Path(directory)/str(i)
                p.write_text('''<section id="replay"><h3>安装环境差异 · P</h3><small>说明</small><div class="scroll"><table><tr><th>变量</th><th>服务启动值</th></tr><tr><td>A</td><td>VALUE</td></tr></table></div>
<div class="recorded-command"><div class="row"><h3>D</h3></div><small>argv</small><pre>export B=VALUE
vllm serve model --additional-config '{"feature":{"count":VALUE}}' --flag</pre></div>
<details><summary>serve.sh</summary><pre>echo VALUE</pre></details></section>'''.replace('VALUE',str(i)) if i<2 else '<html></html>')
                paths.append(p)
            result=compare(paths)
            self.assertTrue(result['errors'][2])
            rows={(r['group'],r['key']):r for r in result['rows']}
            for field in [('P · 环境基线','A · 服务启动值'),('D · 环境变量','B'),('D · 启动参数','--additional-config.feature.count')]:
                self.assertEqual(rows[field]['values'],['0','1',None])
            self.assertIn('+echo 1',rows['脚本快照','serve.sh']['patches'][1])
