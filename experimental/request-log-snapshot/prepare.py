"""Prepare the qualified immutable request-log experiment; leave source untouched."""
from pathlib import Path
import hashlib,json,sys

def main():
    experiment=Path(__file__).resolve().parent
    repo=experiment.parents[1]
    base=repo/'caddy-core/modules/caddyhttp/server.go'
    expected='2d9048677c65189d43962b5181a257cf7c092beb22e7af5d5e54a8b03544110a'
    sources={'snapshot.go': '41a964bf3ba2e696443f5e88ff62909c8fdec151788ec392d2a5d83bc5390321', 'snapshot_test.go': '7880e29c3a1f63d411b6d473e427d8132e324571447e217914f3c5b2df5e06a1', 'extra_test.go': 'e6b22e1b9b8a3d9b3524c286977902c5d798eafb9231c0e17079c7a705c3069d'}
    if hashlib.sha256(base.read_bytes()).hexdigest()!=expected:
        raise SystemExit('Baseline changed; requalification required')
    for name,digest in sources.items():
        if hashlib.sha256((experiment/name).read_bytes()).hexdigest()!=digest:
            raise SystemExit('Experimental source changed; requalification required: '+name)
    if len(sys.argv)!=2:
        raise SystemExit('Usage: prepare.py OUTPUT_DIRECTORY (must not exist)')
    old='loggableReq := zap.Object("request", LoggableHTTPRequest{\n\t\tRequest:              r.Clone(r.Context()),\n\t\tShouldLogCredentials: shouldLogCredentials,\n\t})'
    source=base.read_text()
    if source.count(old)!=1:raise SystemExit('Expected snapshot call absent')
    output=Path(sys.argv[1]).resolve();output.mkdir(parents=True,exist_ok=False)
    server=output/'server.go';server.write_text(source.replace(old,'loggableReq := zap.Object("request", snapshotRequestLog(r, shouldLogCredentials))'),encoding='utf-8',newline='\n')
    replacements={str(base):str(server)}
    virtual={'snapshot.go':'request_log_snapshot_r73.go','snapshot_test.go':'request_log_snapshot_r73_test.go','extra_test.go':'request_log_extra_r73_test.go'}
    for name in sources:
        dest=output/name;dest.write_bytes((experiment/name).read_bytes())
        replacements[str(base.parent/virtual[name])]=str(dest)
    (output/'overlay.json').write_text(json.dumps({'Replace':replacements},indent=2)+'\n')
    (output/'inputs.json').write_text(json.dumps({'baseline_sha256':expected,'overlay_sha256':sources,'experimental_only':True},indent=2)+'\n')
    print(output/'overlay.json')

if __name__=='__main__':main()
