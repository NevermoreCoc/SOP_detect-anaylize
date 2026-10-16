"""Local-only SOP platform demo server; judgment runs in the shared Python kernel.

Existing recordings, labels, SOP files and model weights are read only.
"""
import argparse
import json
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from prototype_sop import platform_api  # noqa: E402

ROUTES = {
    '/api/validate': lambda body: {'errors': platform_api.validate(body['recipe'], body['binding'])},
    '/api/evaluate': lambda body: platform_api.evaluate_run(body['recipe'], body['binding'], body['run'],
                                                            body['observations']),
    '/api/simulate': lambda body: platform_api.simulate(body['recipe'], body['binding'], body.get('case', 'normal')),
    '/api/reference': lambda body: platform_api.reference(body['binding'], body['mode']),
}


class Handler(SimpleHTTPRequestHandler):
    def send_json(self, status, data):
        payload = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == '/api/library':
            self.send_json(200, platform_api.library())
        else:
            super().do_GET()

    def do_POST(self):
        route = ROUTES.get(self.path)
        if route is None:
            self.send_json(404, {'error': '未知接口'})
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))).decode('utf-8'))
            self.send_json(200, route(body))
        except (ValueError, KeyError, TypeError) as error:
            self.send_json(400, {'error': str(error)})

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        super().end_headers()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8767)
    args = parser.parse_args()
    server = ThreadingHTTPServer(('127.0.0.1', args.port), partial(Handler, directory=str(HERE)))
    print(f'SOP demo: http://127.0.0.1:{args.port}/', flush=True)
    server.serve_forever()
