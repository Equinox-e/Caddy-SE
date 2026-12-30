"""Defer the two large static Chroma lookup tables, keep normal registrations."""
from pathlib import Path
import sys,hashlib,subprocess,json
assert __debug__
repo,ref,out=[Path(x).resolve() for x in sys.argv[1:4]]
assert ref.is_dir() and not out.exists()
a=repo/'cmd'/'bedolaga-caddy'/'.se-assets-b0112d1f'/'chroma'
sources={
 'remap.go':'e4a3420f8556cbc0c93ae149da3308ed180088ffd21b2a0a7836cc699b334091',
 'lexers/cl.go':'1cefdc0031976772f58f5c6ad650700a9b9ff2cb768a88fc03072b3218c358d8',
 'lexers/emacs.go':'663970de5c101cee81343f8c6facab976a12a83bf1808087ea2af5f93741504d'}
changes={}
out.mkdir()
for name,identity in sources.items():
 p=a/name
 buf=p.read_bytes()
 assert hashlib.sha256(buf).hexdigest()==identity
 s=buf.decode()
 if name=='remap.go':
  assert s.count('package chroma\n')==1 and s.count('func TypeRemappingLexer(')==1
  s=s.replace('package chroma\n','package chroma\n\nimport "sync"\n')
  s+='''
// SEStaticTypeRemappingLexer is limited to the fixed, private word lists
// in the two built-in Lisp lexers. The general API still takes a snapshot
// as soon as its caller passes a possibly mutable mapping. Only the
// immutable remapping table is deferred, not registration or lexer loading.
func SEStaticTypeRemappingLexer(lexer Lexer, mapping TypeMapping) Lexer {
    resolve := sync.OnceValue(func() func(Token) []Token {
        return TypeRemappingLexer(lexer, mapping).(*remappingLexer).mapper
    })
    return RemappingLexer(lexer, func(t Token) []Token { return resolve()(t) })
}
'''
 else:
  assert s.count('TypeRemappingLexer(')==1
  s=s.replace('TypeRemappingLexer(','SEStaticTypeRemappingLexer(')
 f=out/p.name
 f.write_bytes(s.encode())
 subprocess.run(['gofmt','-w',f],check=True)
 changes[str(p)]=str(f)
for k in ('overlay.json','test.json'):
 data=json.loads((ref/k).read_text('utf-8'))
 assert not changes.keys() & data['Replace'].keys()
 data['Replace'].update(changes)
 (out/k).write_text(json.dumps(data,indent=2))

