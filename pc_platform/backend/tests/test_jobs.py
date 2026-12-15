"""Background jobs: folder store, fixed kinds with checked parameters, a runner that can cancel, progress reports."""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import app.training.job_progress as job_progress
from app.training.benchmark_models import benchmark, percentile
from app.runs import jobs as job_queue


def fake_kind(code):
    """A kind whose single step runs `python -c code` (tests only; real kinds name project scripts)."""
    return job_queue.Kind('测试任务', [{'name': 'n', 'label': '次数', 'type': 'int', 'min': 1, 'max': 5, 'default': 1}],
                          lambda p, output: (f'测试 {p["n"]}', [{'name': '运行', 'argv': ['-c', code]}], {'输出': f'{output}/x'}))


PROGRESS = ("import app.training.job_progress as job_progress,sys;print('你好，任务');job_progress.report(fraction=0.5,message='一半');"
            "job_progress.report(fraction=1.0,history=[{'epoch':1}])")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = job_queue.JobStore(self.tmp / 'jobs')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_queue_order_cancel_and_recover(self):
        a = self.store.create('k', 'A', {}, [], {}, 'out/a', '张三')
        time.sleep(1.01)
        b = self.store.create('k', 'B', {}, [], {}, 'out/b', '张三')
        self.assertEqual(self.store.next_queued()['id'], a['id'], 'oldest first')
        self.assertEqual([j['id'] for j in self.store.list()], [b['id'], a['id']], 'newest first in the list')
        self.assertEqual(self.store.cancel(a['id'])['state'], 'cancelled', 'a queued job is cancelled at once')
        with self.assertRaisesRegex(ValueError, '已经结束'):
            self.store.cancel(a['id'])
        self.store.update(b['id'], state='running')
        self.store.cancel(b['id'])
        self.assertTrue(self.store.cancel_requested(b['id']), 'a running job gets a cancel marker')
        self.store.recover()
        self.assertEqual(self.store.get(b['id'])['state'], 'failed')
        self.assertIn('服务重启', self.store.get(b['id'])['error'])
        with self.assertRaises(ValueError):
            self.store.folder('../x')
        with self.assertRaises(KeyError):
            self.store.get('nope')

    def test_log_tail_keeps_the_last_state_of_progress_bars(self):
        job = self.store.create('k', 'A', {}, [], {}, 'o', '张三')
        self.store.log_path(job['id']).write_bytes('开始\n 10%\r 50%\r100%\n\x1b[K完成\n'.encode('utf-8'))
        self.assertEqual(self.store.log_tail(job['id']).splitlines(), ['开始', '100%', '完成'], 'no terminal codes')

    def test_model_names_in_titles(self):
        self.assertEqual(job_queue.model_name('outputs/wrench_heads_v1/fit/weights/last.pt'), 'wrench_heads_v1')
        self.assertEqual(job_queue.model_name('models/parts.pt'), 'parts.pt')


class KindTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / 'data/boxes').mkdir(parents=True)
        (self.tmp / 'data/boxes/data.yaml').write_text('train: images/train\nval: images/train\n', encoding='utf-8')
        (self.tmp / 'data/pens').mkdir()
        (self.tmp / 'data/pens/data.yaml').write_text('kpt_shape: [2, 3]\nval: images/val\n', encoding='utf-8')
        (self.tmp / 'outputs/old/fit/weights').mkdir(parents=True)
        (self.tmp / 'outputs/old/fit/weights/last.pt').write_bytes(b'x')
        (self.tmp / 'configs/bindings/b').mkdir(parents=True)
        (self.tmp / 'models').mkdir()
        (self.tmp / 'models/parts.pt').write_bytes(b'x')
        (self.tmp / 'configs/bindings/b/v1.json').write_text(json.dumps(
            {'id': 'b', 'models': {'parts': {'weights': 'models/parts.pt'}, 'gone': {'weights': 'models/none.pt'}}}), encoding='utf-8')
        self.registry = self.tmp / 'registry.json'
        self.registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
        self.ctx = {'root': self.tmp, 'registry': self.registry, 'configs': self.tmp / 'configs'}
        self.store = job_queue.JobStore(self.tmp / 'jobs')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_datasets_and_weights_are_discovered(self):
        found = {d['path']: d for d in job_queue.datasets(self.tmp)}
        self.assertEqual(found['data/boxes/data.yaml']['kind'], 'detector')
        self.assertIn('训练回看', found['data/boxes/data.yaml']['note'])
        self.assertEqual(found['data/pens/data.yaml']['kind'], 'keypoints')
        labels = {w['path']: w['label'] for w in job_queue.weights(self.tmp / 'configs', self.tmp)}
        self.assertEqual(labels['models/parts.pt'], 'b · parts')
        self.assertNotIn('models/none.pt', labels, 'missing weight files are not offered')
        self.assertEqual(len(labels), 2)

    def test_parameters_are_checked_and_steps_come_from_the_kind(self):
        catalog = job_queue.kind_catalog(job_queue.KINDS, self.ctx)
        self.assertEqual([c['value'] for c in catalog['train-keypoints']['params'][0]['choices']],
                         ['data/pens/data.yaml'])
        self.assertEqual(catalog['train-detector']['params'][2]['choices'][3], {'value': 640, 'label': '640'})
        data = 'data/boxes/data.yaml'
        with self.assertRaisesRegex(ValueError, '发起人'):
            job_queue.create_job(self.store, job_queue.KINDS, self.ctx, 'train-detector', {'data': data}, ' ')
        with self.assertRaisesRegex(ValueError, '不支持'):
            job_queue.create_job(self.store, job_queue.KINDS, self.ctx, 'rm -rf', {}, '张三')
        with self.assertRaisesRegex(ValueError, '数据集须从列表中选择'):
            job_queue.create_job(self.store, job_queue.KINDS, self.ctx, 'train-detector', {'data': '../x.yaml'}, '张三')
        with self.assertRaisesRegex(ValueError, '训练轮数须在 1～300'):
            job_queue.create_job(self.store, job_queue.KINDS, self.ctx, 'train-detector', {'data': data, 'epochs': 0}, '张三')
        job = job_queue.create_job(self.store, job_queue.KINDS, self.ctx, 'train-detector',
                                   {'data': data, 'epochs': '3', 'extra': 'ignored'}, '张三')
        self.assertEqual(job['params'], {'data': data, 'epochs': 3, 'imgsz': 640})
        self.assertEqual(job['steps'][0]['argv'], ['app/training/train_box_detector.py', 'train', '--data', data, '--epochs', '3',
                                                    '--imgsz', '640', '--output', f'outputs/jobs/{job["id"]}'])
        self.assertEqual(job['results']['权重'], f'outputs/jobs/{job["id"]}/fit/weights/last.pt')


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = job_queue.JobStore(self.tmp / 'jobs')
        self.cwd = Path(job_queue.ROOT)   # the step imports project modules

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def job(self, code):
        return job_queue.create_job(self.store, {'t': fake_kind(code)}, {}, 't', {'n': 2}, '张三')

    def test_a_step_reports_progress_and_output(self):
        job = self.job(PROGRESS)
        done = job_queue.run_job(self.store, job['id'], self.cwd, poll=0.05)
        self.assertEqual(done['state'], 'done', done.get('error'))
        self.assertEqual(self.store.progress(job['id'])['fraction'], 1.0)
        self.assertEqual(self.store.progress(job['id'])['message'], '一半', 'later reports merge into earlier ones')
        self.assertIn('你好，任务', self.store.log_tail(job['id']))

    def test_a_failing_step_fails_the_job_with_its_last_lines(self):
        job = self.job("import sys;print('坏了');sys.exit(3)")
        failed = job_queue.run_job(self.store, job['id'], self.cwd, poll=0.05)
        self.assertEqual(failed['state'], 'failed')
        self.assertIn('退出码 3', failed['error'])
        self.assertIn('坏了', failed['error'])

    def test_cancel_stops_a_running_step(self):
        job = self.job('import time;time.sleep(60)')
        result = {}
        thread = threading.Thread(target=lambda: result.update(job_queue.run_job(self.store, job['id'], self.cwd, 0.05)))
        start = time.time()
        thread.start()
        while self.store.get(job['id'])['state'] != 'running':
            time.sleep(0.05)
        time.sleep(0.5)
        self.store.cancel(job['id'])
        thread.join(30)
        self.assertEqual(result['state'], 'cancelled')
        self.assertLess(time.time() - start, 25)


class ApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app.storage import Store
        from app.api import create_app
        self.tmp = Path(tempfile.mkdtemp())
        registry = self.tmp / 'registry.json'
        registry.write_text(json.dumps({'schemaVersion': 'sop.video_registry.v1', 'videos': []}), encoding='utf-8')
        app = create_app(Store(self.tmp / 'platform_data'), registry=registry, job_kinds={'t': fake_kind(PROGRESS)})
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_create_follow_and_cancel_over_http(self):
        self.assertEqual(self.client.get('/api/jobs/kinds').json()['t']['title'], '测试任务')
        bad = self.client.post('/api/jobs', json={'kind': 't', 'params': {'n': 9}, 'by': '张三'})
        self.assertEqual(bad.status_code, 400)
        job = self.client.post('/api/jobs', json={'kind': 't', 'params': {'n': 1}, 'by': '张三'}).json()
        for _ in range(200):
            detail = self.client.get(f'/api/jobs/{job["id"]}').json()
            if detail['job']['state'] in job_queue.FINISHED:
                break
            time.sleep(0.1)
        self.assertEqual(detail['job']['state'], 'done', detail['job'].get('error'))
        self.assertEqual(detail['progress']['history'], [{'epoch': 1}])
        self.assertIn('你好', detail['log'])
        self.assertEqual(self.client.get('/api/jobs').json()[0]['id'], job['id'])
        self.assertEqual(self.client.post(f'/api/jobs/{job["id"]}/cancel').status_code, 400)
        self.assertEqual(self.client.get('/api/jobs/nope').status_code, 404)


class ProgressTests(unittest.TestCase):
    def test_reports_do_nothing_outside_a_job(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(job_progress.ENV, None)
            job_progress.report(fraction=1)   # no file, no error

    def test_training_epochs_are_reported(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            callbacks = {}
            model = mock.Mock()
            model.add_callback.side_effect = lambda name, fn: callbacks.setdefault(name, fn)
            with mock.patch.dict(os.environ, {job_progress.ENV: str(tmp / 'p.json')}):
                job_progress.attach_training(model, 4)
                trainer = mock.Mock(epoch=1, tloss=None, metrics={'metrics/mAP50(B)': 0.61234567, 'fitness': 'x'})
                trainer.label_loss_items.return_value = {'train/box_loss': 1.5}
                callbacks['on_fit_epoch_end'](trainer)
                final = mock.Mock(epoch=4, tloss=None, metrics={'metrics/mAP50(B)': 0.7, 'val/box_loss': 1})
                final.label_loss_items.return_value = {}
                callbacks['on_fit_epoch_end'](final)   # Ultralytics' validation of the final weights
            progress = job_progress.read(tmp / 'p.json')
            self.assertEqual(progress['final'], {'metrics/mAP50(B)': 0.7}, 'the final validation is not another epoch')
            self.assertEqual((progress['epoch'], progress['fraction'], progress['epochs']), (2, 1.0, 4))
            self.assertEqual(progress['history'], [{'epoch': 2, 'train/box_loss': 1.5, 'metrics/mAP50(B)': 0.61235}])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class BenchmarkTests(unittest.TestCase):
    def test_timing_summary(self):
        calls = []
        result = benchmark(None, ['f'] * 20, predict=lambda frame: calls.append(frame))
        self.assertEqual(len(calls), 25, 'five warm-up frames, then every frame timed')
        self.assertEqual(result['frames'], 20)
        self.assertGreater(result['fps'], 0)
        self.assertEqual(percentile([1, 2, 3, 4, 5], .5), 3)
        self.assertEqual(percentile([1, 2, 3, 4, 5], .9), 5)


if __name__ == '__main__':
    unittest.main()
