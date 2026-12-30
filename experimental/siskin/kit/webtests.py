"""Private module graph for caddyhttp tests. Release modules are unmodified."""
from pathlib import Path
import re,sys
assert __debug__
repo=Path(sys.argv[1]).resolve()
d=repo/'cmd/bedolaga-caddy/.se-assets-b0112d1f'
core=repo/'caddy-core'
def prepare(stem):
 mod=(d/(stem+'.mod')).read_text('utf-8-sig')
 sums=set((d/(stem+'.sum')).read_text('utf-8-sig').splitlines())
 check=(core/'go.sum').read_text('utf-8-sig').splitlines()
 graph=(core/'go.mod').read_text('utf-8-sig')
 for module in ('github.com/kylelemons/godebug','github.com/stretchr/testify','github.com/davecgh/go-spew','github.com/pmezard/go-difflib','gopkg.in/yaml.v3'):
  version,=re.findall(r'(?m)^\s*'+re.escape(module)+r' (v[^\s]+)',graph)
  old=re.findall(r'(?m)^\s*(?:require )?'+re.escape(module)+r' (v[^\s]+)',mod)
  if not old:mod+='\nrequire '+module+' '+version+' // indirect\n'
  else:assert old==[version]
  for part in ('','/go.mod'):
   h,=[l for l in check if l.startswith(module+' '+version+part+' h1:')]
   sums.add(h)
 for ext,code in [('mod',mod),('sum','\n'.join(sorted(sums))+'\n')]:
  target=d/(stem+'web.'+ext)
  if target.exists():assert target.read_text('utf-8-sig')==code
  else:
   with target.open('x',encoding='utf-8',newline='\n')as f:f.write(code)
stem=sys.argv[2] if len(sys.argv)>2 else 'flow'
assert stem.isalpha() and stem.isascii()
prepare(stem)
