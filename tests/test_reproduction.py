import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchvision_dump.capture import reproduction as repro
from benchvision_dump import config


class ReproductionTests(unittest.TestCase):
    def test_custom_environment_rules(self):
        with patch.dict(os.environ, {"BMV_ENV_EXTRA":"CLIENT_", "BMV_ENV_SKIP":"APP_PRIVATE_"}, clear=True):
            data = repro.snapshot(["vllm"], env={
                "BMV_ENV_EXTRA":"APP_,ONE", "BMV_ENV_SKIP":"APP_SKIP", "BMV_ENV_ALL":"1",
                "ONE":"one", "CLIENT_MODE":"yes", "APP_X":"x", "APP_SKIP":"excluded",
                "APP_PRIVATE_X":"excluded", "APP_COOKIE":"secret", "OTHER":"private",
                "IR_AB_DIR":"/opt/dsv41", "DSV41_PREWARM_CANNBOTDSL":"1"})
            self.assertEqual(data["env_snapshot"], {
                "ONE":"one", "CLIENT_MODE":"yes", "APP_X":"x", "APP_COOKIE":"***",
                "IR_AB_DIR":"/opt/dsv41", "DSV41_PREWARM_CANNBOTDSL":"1"})

    def test_discovery_is_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/'run.sh').write_text('exec python3 -u client.py')
            (root/'client.py').write_text('print("example")')
            (root/'other.py').write_text('raise SystemExit()')
            data = repro.snapshot(['bash','run.sh'], d, {}, True)
            self.assertEqual([x['source'] for x in data['scripts']],['argv','literal reference'])
            self.assertEqual(data['scripts'][1]['text'],'print("example")')
            self.assertFalse(repro.snapshot(['bash','run.sh'],d,{})['scripts'])

    def test_mask_and_special_files(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/'run.sh').write_text('export API_KEY=private-value')
            (root/'link.sh').symlink_to('run.sh')
            os.mkfifo(root/'pipe.py')
            (root/'large.py').write_text('a'*65537)
            data = repro.snapshot(['bash','run.sh','link.sh','pipe.py','large.py','--api-key','private-value'],
                                  d,{'BMV_ENV_ALL':'1','OTHER':'private-value','VLLM_PASSWORD':'private-value'},True)
            self.assertNotIn('private-value',str(data))
            self.assertTrue(all('text' not in item for item in data['scripts']))

    def test_session_join(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,{'BMV_HOME':d}):
            for name in ('a','b'):
                config.atomic_write_json(config.servers_dir()/(name+'.json'),
                                         dict(server_run_id=name,reproduction={'pid':name}))
            record={}
            repro.attach(record,{},dict(instances=[dict(run_id='b')]))
            self.assertEqual(record['server_reproduction'],{'b':{'pid':'b'}})

    def test_model_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'config.json').write_text('{"model_type":"demo"}')
            self.assertEqual(repro.snapshot(['vllm','serve','.'],d,{})['model_config']['model_type'],'demo')

    def test_explicit_orchestration(self):
        with tempfile.TemporaryDirectory() as d:
            entry = Path(d)/'orchestrate.sh'
            entry.write_text('echo ready')
            data = repro.snapshot(['vllm','serve','x'],d,{})
            repro.add_launchers(data,[str(entry)])
            self.assertEqual(data['scripts'][0]['source'],'user supplied')
            self.assertEqual(data['scripts'][0]['text'],'echo ready')

    def test_standard_numeric_details(self):
        from benchvision_dump.capture import recorder
        _, metrics, extra = recorder.split_result(dict(input_lens=[10]*8000, output_lens=[3]*8000,
            ttfts=[0.1]*8000, start_times=[840292.5]*8000, generated_texts=['text']*8000))
        self.assertEqual(len(extra['start_times']),8000)
        self.assertEqual(len(extra['ttfts']),8000)
        self.assertEqual(len(extra['input_lens']),8000)
        self.assertNotIn('generated_texts',extra)
        self.assertNotIn('ttfts',metrics.get('_dropped',{}))

    def test_do_not_invent_command(self):
        from benchvision_dump import pd_report
        data = dict(benchmark_script='trial=(python3 -S -u -m benchvision_dump.capture.pd_trial)\n"${trial[@]}" --count 999',
                    client={'count':999,'salt':'generated'})
        html,_ = pd_report.command_details(data)
        self.assertIn('未采集到',html)
        self.assertNotIn('pd_trial',html)
        self.assertNotIn('复制压测命令',html)
        data['reproduction']={'launch_argv':['bash','wrapper.sh'],'pid':42,'provenance':'submitted argv'}
        data['process_observation']={'processes':[dict(pid=42,launch_argv=['custom-app','--count','11'])]}
        html,_ = pd_report.command_details(data)
        self.assertIn('bash wrapper.sh',html)
        self.assertIn('--count 11',html)
        self.assertNotIn('999',html)
        self.assertNotIn('--salt',html)

    @unittest.skipUnless(os.path.exists('/proc/self/cmdline') or __import__('sys').platform=='darwin','process snapshot')
    def test_shell_exec_and_arguments(self):
        import subprocess,sys
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'work job.py').write_text('import time; time.sleep(3)')
            (root/'wrapper.sh').write_text('export OMP_NUM_THREADS=7\nexec "$1" -S "work job.py" "two words" "" --api-key private-value')
            with subprocess.Popen(['bash','wrapper.sh',sys.executable],cwd=root) as proc:
                try:
                    snapshots=repro.observe_child(proc,True)
                    self.assertTrue(snapshots)
                    node=snapshots[-1]
                    self.assertEqual(node['pid'],proc.pid)
                    self.assertEqual(node['launch_argv'][2:5],['work job.py','two words',''])
                    self.assertEqual(node['env_snapshot']['OMP_NUM_THREADS'],'7')
                    self.assertEqual(Path(node['cwd']).resolve(),root.resolve())
                    self.assertNotIn('private-value',str(node))
                finally:
                    proc.terminate()

    def test_non_exec_wrapper(self):
        import sys, subprocess
        if not sys.platform.startswith(('linux','darwin')):
            self.skipTest('process snapshots unavailable')
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'run.sh').write_text('export OMP_NUM_THREADS=4\n"$1" job.py abc\necho done')
            (root/'job.py').write_text('import time; time.sleep(1.5)')
            with subprocess.Popen(['bash','run.sh',sys.executable],cwd=d,stdout=subprocess.DEVNULL) as p:
                nodes=repro.observe_child(p)
                self.assertTrue(any(n["pid"]==p.pid for n in nodes))
                children=[n for n in nodes if n["parent_pid"]==p.pid and n['launch_argv'][-2:]==['job.py','abc']]
                self.assertEqual(len(children),1)
                self.assertEqual(children[0]['env_snapshot']['OMP_NUM_THREADS'],'4')

    def test_short_command_no_fallback(self):
        import subprocess
        with subprocess.Popen(['true']) as child:
            child.wait()
            self.assertEqual(repro.observe_child(child),[])

    def test_no_script_substitution(self):
        from benchvision_dump import pd_report
        html,_=pd_report.command_details({'reproduction':dict(
            launch_argv=['bash','unmodified.sh'],provenance='submitted argv',
            scripts=[dict(path='unmodified.sh',source='argv',text='exec python3 fake.py --fake-flag')])})
        self.assertNotIn('fake.py',html)
        self.assertIn('bash unmodified.sh',html)
        self.assertIn('未采集到',html)
