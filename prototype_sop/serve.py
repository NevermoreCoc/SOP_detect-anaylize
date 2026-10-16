"""Local-only, in-memory SOP platform demo; existing model files are read-only."""
import argparse
import csv
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path

HERE=Path(__file__).resolve().parent
PROJECT=HERE.parent

class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path=='/api/reference':
            ref=PROJECT/'outputs/paint_action_review_20261014_01/reference'
            metadata=json.loads((ref/'action_reference.json').read_text(encoding='utf-8'))
            manual=[]
            for row in csv.DictReader((ref/'reviewed_events.csv').open(encoding='utf-8-sig',newline='')):
                manual.append({**row,'label':int(row['label']),'start_s':float(row['start_s']),
                               'end_s':float(row['end_s']),'completed':row['completed'].lower()=='true',
                               'target_id':row['target_id'] or None})
            candidate_path=PROJECT/'outputs/paint_temporal_trial_20261014_01/candidate_events.csv'
            candidates=[{**row,'label':int(row['label']) if row['label'] else None,
                         'start_s':float(row['start_s']),'end_s':float(row['end_s']),
                         'confidence':float(row['confidence']) if row['confidence'] else None}
                        for row in csv.DictReader(candidate_path.open(encoding='utf-8-sig',newline=''))]
            data=json.dumps({'bindingId':'oil-tank-reference-station','sourceVideo':metadata['source_video'],
                             'manual':manual,'candidates':candidates},ensure_ascii=False).encode('utf-8')
            self.send_response(200);self.send_header('Content-Type','application/json; charset=utf-8')
            self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        else:super().do_GET()
    def end_headers(self):
        self.send_header('Cache-Control','no-store');super().end_headers()

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port',type=int,default=8767)
    args=parser.parse_args()
    server=ThreadingHTTPServer(('127.0.0.1',args.port),partial(Handler,directory=str(HERE)))
    print(f'SOP demo: http://127.0.0.1:{args.port}/',flush=True)
    server.serve_forever()
