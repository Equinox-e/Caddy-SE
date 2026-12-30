"""Layer per-policy resumption control over the validated SE L4 overlay."""
from pathlib import Path
import json
import subprocess
import sys
repo,base,out=map(lambda p:Path(p).resolve(),sys.argv[1:4])
out.mkdir()
def install(path,replacements):
    text=path.read_text(encoding="utf-8")
    for a,b in replacements:
        assert text.count(a)==1,(path,a)
        text=text.replace(a,b)
    dst=out/path.name
    dst.write_bytes(text.encode())
    subprocess.run(['gofmt','-w',dst],check=True)
    return {str(path):str(dst)}
cmd=repo/'cmd/bedolaga-caddy/main.go'
pol=repo/'caddy-core/modules/caddytls/connpolicy.go'
mods=install(cmd,[('_ "github.com/caddyserver/caddy/v2/modules/caddypki"','''_ "github.com/caddyserver/caddy/v2/modules/caddypki"
    _ "github.com/caddyserver/caddy/v2/modules/caddytls/standardstek"''')])
mods.update(install(pol,[
    ('// Enables and configures TLS client authentication.', '''// Do not issue or accept session tickets on this connection policy.
    // Useful for dedicated origins whose clients always open a fresh session.
    // A false value inherits the TLS application policy.
    DisableSessionTickets bool `json:"disable_session_tickets,omitempty"`

    // Enables and configures TLS client authentication.'''),
    ('// session tickets support\n\tif tlsApp.SessionTickets != nil {','''// Do not register this policy for session key updates if resumption
    // has been turned off. Application-wide restrictions still apply.
    if p.DisableSessionTickets {
        cfg.SessionTicketsDisabled = true
    } else if tlsApp.SessionTickets != nil {''')]))
for name in ['overlay','test']:
    o=json.loads((base/(name+'.json')).read_text())
    assert not o['Replace'].keys() & mods.keys()
    o['Replace'].update(mods)
    (out/(name+'.json')).write_text(json.dumps(o,indent=2))

