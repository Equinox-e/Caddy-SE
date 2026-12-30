"""Caddy SE, private build overlay for the pinned Go toolchain and CA bundle."""
from pathlib import Path
import sys, subprocess, hashlib, json
if not __debug__:raise SystemExit("use Python with assertions enabled")
repo,ref,out=[Path(x).resolve() for x in sys.argv[1:4]]
flavor=sys.argv[4]
assert flavor in ['seed','late'] and not out.exists()
d=repo/'cmd'/'bedolaga-caddy'
a=d/'.se-assets-b0112d1f'
assert a.is_dir() and a.resolve()==a and not (a/(flavor+'.mod')).exists()
target=a/('roots-'+flavor)
assert not target.exists()
def go(*args):
 return subprocess.check_output(['go',*args],cwd=d,encoding="utf-8").strip()
env=go('env','GOROOT','GOVERSION','GOOS','GOARCH').splitlines()
assert env[1:]==['go1.27.2','linux','amd64']
std=Path(env[0])/'src'/'crypto'/'x509'
mod='golang.org/x/crypto/x509roots/fallback'
p=Path(go('list','-modfile=./.se-assets-b0112d1f/gate.mod','-m','-f','{{.Dir}}',mod))
assert p.is_dir() and p.name.endswith('@v0.0.0-20260213171211-a408498e5541')
def check(f,h):
 x=f.read_bytes()
 assert hashlib.sha256(x).hexdigest()==h,f
 return x
manifest={
 'go.mod':'cadc706d90521fd7341adfd57263c447985d90b8350c3acec32ac63567ec6a17',
 'LICENSE':'911f8f5782931320f5b8d1160a76365b83aea6447ee6c04fa6d5591467db9dad',
 'fallback.go':'fbdd56cfc3383f8b84fc4035488fd7af50d2a186fcbe5c7e6e19f984ae6b6ce1',
 'bundle/bundle.der':'1dc8779af28c615281ea91a3cb1200454bc6ecf7500b13098ce69f18e1756319',
 'bundle/bundle.go':'dcf7f9a432f1c987faca203ca6c6b0c5d8372f10e16278bfc229245e28a024a1',
 'bundle/roots.go':'692c7dcd059312d358c409d18fe2ea4a0f43d5f8968c940cce3ab811ac44080e'}
files={name:check(p/name,h)for name,h in manifest.items()}
def edit(s,a,b):
 assert s.count(a)==1,a
 return s.replace(a,b)
f=files['fallback.go'].decode()
if flavor=='seed':
 src=std/'cert_pool.go'
 x=check(src,'55c06381b5b666ed6882a70de1872392425724ea8b2c728a285a239b31d3edbd').decode()
 f=edit(f,'''\t\tif c.Constraint == nil {
\t\t\tp.AddCert(cert)
\t\t} else {
\t\t\tp.AddCertWithConstraint(cert, c.Constraint)
\t\t}''','''\t\tp.SEAddEmbeddedRoot(cert, c.Constraint)''')
 x+='''
// SEAddEmbeddedRoot indexes an already parsed root from the immutable
// embedded DER bundle. Mirror the lazy cache used by AppendCertsFromPEM,
// retaining every per-root constraint. No OS, application or caller-provided
// certificate is routed through this method by Caddy SE.
func (s *CertPool) SEAddEmbeddedRoot(cert *Certificate, constraint func([]*Certificate) error) {
    if cert==nil {panic("adding nil Certificate to CertPool")}
    raw:=cert.Raw
    get:=sync.OnceValues(func() (*Certificate,error) {
        return ParseCertificate(raw)
    })
    s.addCertFunc(sha256.Sum224(raw),string(cert.RawSubject),get,constraint)
}
'''
else:
 src=std/'root.go'
 x=check(src,'bcad6caaa9c0780b87b0509e112600996514184abe1e304bf468e200cacb6223').decode()
 f=edit(f,'x509.SetFallbackRoots(newFallbackCertPool())','x509.SESetEmbeddedRoots(newFallbackCertPool)')
 x=edit(x,'\tuseFallbackRoots bool\n','''\tuseFallbackRoots bool
    // Protected by systemRootsMu. Only the pinned static bundle registers.
    seEmbeddedPool func() *CertPool
''')
 x=edit(x,'\tfallbackRoots := systemRoots\n','''    fallbackRoots := systemRoots
    build:=seEmbeddedPool
    seEmbeddedPool=nil
''')
 x=edit(x,'if fallbackRoots == nil {','if fallbackRoots == nil && build == nil {')
 x=edit(x,'\tsystemRoots, systemRootsErr = fallbackRoots, nil','''    if build != nil {
        // The builder is the original newFallbackCertPool. It can parse
        // only the pinned bundle and must never call SystemCertPool.
        systemRoots=nil
        fallbackRoots=build()
        if fallbackRoots==nil { panic("embedded certificate pool is nil") }
    }
    systemRoots, systemRootsErr = fallbackRoots, nil''')
 x=edit(x,'\tsystemRootsMu.Lock()\n\tdefer systemRootsMu.Unlock()\n\n\tif fallbacksSet {','''    seRegisterRoots(roots,nil)
}

// SESetEmbeddedRoots registers the unchanged builder at the original call
// site. It must not depend on I/O, mutable state, or system roots.
func SESetEmbeddedRoots(build func() *CertPool) {
    if build==nil {panic("nil embedded certificate builder")}
    seRegisterRoots(nil,build)
}

func seRegisterRoots(roots *CertPool, build func() *CertPool) {
    systemRootsMu.Lock()
    defer systemRootsMu.Unlock()

    if fallbacksSet {''')
 x=edit(x,'\t\tsystemRoots = roots\n','''        systemRoots = roots
        seEmbeddedPool = build
''')
 x=edit(x,'\tsystemRoots, systemRootsErr = roots, nil','''    if build!=nil {
        roots=build()
        if roots==nil {panic("embedded certificate pool is nil")}
    }
    systemRoots, systemRootsErr = roots, nil''')
files['fallback.go']=f.encode()
out.mkdir()
target.mkdir()
(target/'bundle').mkdir()
for name,buf in files.items():(target/name).write_bytes(buf)
dest=out/src.name
dest.write_bytes(x.encode())
subprocess.run(['gofmt','-w',dest,target/'fallback.go'],check=True)
(a/(flavor+'.mod')).write_bytes((a/'gate.mod').read_bytes()+f'\nreplace {mod} => ./.se-assets-b0112d1f/{target.name}\n'.encode())
(a/(flavor+'.sum')).write_bytes((a/'gate.sum').read_bytes())
for n in ('overlay.json','test.json'):
 data=json.loads((ref/n).read_text('utf-8'))
 assert str(src) not in data['Replace']
 data['Replace'][str(src)]=str(dest)
 (out/n).write_text(json.dumps(data,indent=2))

