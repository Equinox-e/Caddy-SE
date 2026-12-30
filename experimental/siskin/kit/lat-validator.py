"""Add local Unix endpoints in the Go configuration validation overlay."""
from pathlib import Path
import sys,json,subprocess
repo,ref,out=map(lambda a:Path(a).resolve(),sys.argv[1:4])
here=Path(__file__).parent.resolve()
assert __debug__ and not out.exists()
out.mkdir()
key=repo/'cmd'/'bedolaga-caddy'/'se_xhttp.go'
mapping=json.loads((ref/'overlay.json').read_text())
s=Path(mapping['Replace'][str(key)]).read_text('utf-8')
def edit(before,after):
    global s
    assert s.count(before)==1,before
    s=s.replace(before,after)
edit('\t"unsafe"\n','\t"unicode"\n\t"unicode/utf8"\n\t"unsafe"\n')
edit('\tfor _, v := range values {\n\t\tp, e := netip.ParseAddrPort(v)',r'''	for i, v := range values {
		// Only the two explicitly configured HTTP origins may use a Unix
		// socket. The frontend and general fallback still require loopback.
		if i<2 && strings.HasPrefix(v,"unix/") {
			name:=strings.TrimPrefix(v,"unix/")
			if !utf8.ValidString(name) || len(name)>107 || len(name)<2 || name[0]!='/' ||
				filepath.Clean(name)!=name || strings.ContainsAny(name,"{}|\\") ||
				strings.IndexFunc(name,unicode.IsControl)!=-1 {
				return fmt.Errorf("invalid Unix origin %q",v)
			}
			continue
		}
		p, e := netip.ParseAddrPort(v)''')
source=out/'se_xhttp.go'
source.write_bytes(s.encode())
subprocess.run(['gofmt','-w',source],check=True)
for k in ('overlay','test'):
    o=json.loads((ref/(k+'.json')).read_text())
    o['Replace'][str(key)]=str(source)
    if k=='test':
        o['Replace'][str(key.with_name('se_local_io_test.go'))]=str(here/'lat-validator_test.go')
    (out/(k+'.json')).write_text(json.dumps(o,indent=2))

