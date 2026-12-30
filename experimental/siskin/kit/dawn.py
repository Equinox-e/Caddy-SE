"""Defer strictly internal descriptor parsing and procfs regular expressions.
Only private copies of the pinned modules are touched. This leaves every Caddy
registration, certificate issuer, logging backend and metric available.
"""
import re,sys,hashlib,shutil,json
from pathlib import Path
import subprocess as sp
assert __debug__
here=Path(__file__).parent.resolve()
repo=Path(sys.argv[1]).resolve()
cmd=repo/'cmd/bedolaga-caddy'
p=cmd/'.se-assets-b0112d1f'
mod=(p/'flow.mod').read_text('utf-8-sig')
def sha(f):return hashlib.sha256(f.read_bytes()).hexdigest()
def one(s,a,b):
 assert s.count(a)==1,(a,s.count(a))
 return s.replace(a,b)
def put(f,s,fmt=False):
 b=s.encode()
 if fmt:b=sp.check_output(['gofmt'],input=b)
 if f.exists():assert f.read_bytes()==b,f
 else:
  with f.open('xb') as z:z.write(b)
def new(name,version,label):
 global mod
 f=Path(sp.check_output(['go','list','-m','-modfile=./.se-assets-b0112d1f/flow.mod','-f','{{.Dir}}',name],cwd=cmd,text=True).strip())
 assert f.name==name.split('/')[-1]+'@'+version and f.is_dir() and not f.is_symlink()
 assert f.resolve()==f and not any(g.is_symlink()for g in f.rglob('*'))
 dst=p/('dawn-'+label)
 if not dst.exists():
  shutil.copytree(f,dst,copy_function=shutil.copyfile)
 assert dst.is_dir() and dst.resolve()==dst and sha(dst/'go.mod')==sha(f/'go.mod')
 assert ('replace '+name+' ')not in mod
 mod+='\nreplace '+name+' => ./.se-assets-b0112d1f/'+dst.name+'\n'
 return f,dst
proto,pdir=new('google.golang.org/protobuf','v1.36.11','proto')
proc,fsdir=new('github.com/prometheus/procfs','v0.20.1','procfs')
changes={}
regex={}
for f in sorted(proc.glob("*.go")):
 if f.name.endswith('_test.go'):continue
 src=f.read_text('utf-8-sig')
 names=[]
 def lazy(m):
  name=m[1]
  assert name not in regex
  names.append(name);regex[name]=m[2]
  return name+' = seDeferredRegexp(func() *regexp.Regexp {return regexp.MustCompile('+m[2]+')})'
 if 'regexp.MustCompile(' not in src:continue
 text=re.sub(r'\b(\w+)\s*=\s*regexp.MustCompile\((`[^`]+`)\)',lazy,src)
 if not names:continue
 assert len(names)==src.count('regexp.MustCompile(')
 for name in names:
  occurrences=len(re.findall(r'\b'+name+r'\b',src))
  text,n=re.subn(r'\b'+name+r'\.(?=\w+\()',name+'().',text)
  assert occurrences==n+1 and n>0,(name,n,occurrences)
 # A change in the pinned module that introduces a reference in another file
 # must be reviewed before it can enter this overlay.
 z=here/('lazy_'+f.name)
 put(z,text,True)
 changes[str(fsdir/f.name)]=str(z)
assert len(regex)==22 and len(changes)==8,(len(regex),len(changes))
helper=here/'lazy_pattern.go'
put(helper,"""package procfs
import("regexp";"sync")
func seDeferredRegexp(build func() *regexp.Regexp) func() *regexp.Regexp {
 return sync.OnceValue(build)
}
""",True)
assert not (fsdir/'se_pattern.go').exists()
changes[str(fsdir/'se_pattern.go')]=str(helper)
a=proto/'reflect/protodesc/editions.go'
assert sha(a)=='1a690fc5c08405e761c945ea360479efaba7aa7eec2a945926ea2ed46682cb09'
text=a.read_text('utf-8-sig')
text=one(text,'var defaults = &descriptorpb.FeatureSetDefaults{}\n','')
text=one(text,'func init() {\n\terr := proto.Unmarshal(editiondefaults.Defaults, defaults)','''// The embedded edition table is only needed when a descriptor is built.
var seEditionDefaults=sync.OnceValue(func() *descriptorpb.FeatureSetDefaults {
 defaults := &descriptorpb.FeatureSetDefaults{}
 err := proto.Unmarshal(editiondefaults.Defaults, defaults)''')
text=one(text,'\n}\n\nfunc fromEditionProto','\n return defaults\n})\n\nfunc fromEditionProto')
text=one(text,'\tdefaultsCacheMu.Lock()','\tdefaults := seEditionDefaults()\n\tdefaultsCacheMu.Lock()')
q=here/'lazy_editions.go'
put(q,text,True)
changes[str(pdir/'reflect/protodesc/editions.go')]=str(q)
put(p/'dawn.mod',mod)
if not (p/'dawn.sum').exists():shutil.copyfile(p/'flow.sum',p/'dawn.sum')
assert sha(p/'dawn.sum')==sha(p/'flow.sum')
put(here/'dawn-replace.json',json.dumps(changes,indent=2))
# Targeted tests are run in a separate package so that the network proxy
# never receives fixture data, profiler settings, or test-only code.
tp=here/'lazy_pattern_test.go'
checks='\n'.join('  if v:='+k+'();v.String()!='+v+' || v!='+k+'() {t.Error("pattern '+k+'")}'for k,v in regex.items())
put(tp,'''package procfs
import ("sync";"testing")
func TestSEPatterns(t *testing.T) {
 var wg sync.WaitGroup
 for i:=0;i<16;i++ {
 wg.Add(1)
 go func(){defer wg.Done()
 '''+checks+'''
 }()
 }
 wg.Wait()
}
''',True)
draft=here/'lazy_editions_test.go'
put(draft,'''package protodesc
import (
 "sync"
 "testing"
 "google.golang.org/protobuf/internal/editiondefaults"
 "google.golang.org/protobuf/internal/filedesc"
 "google.golang.org/protobuf/proto"
 "google.golang.org/protobuf/types/descriptorpb"
)
func TestSEEditions(t *testing.T) {
 var expected descriptorpb.FeatureSetDefaults
 if err:=proto.Unmarshal(editiondefaults.Defaults,&expected);err!=nil { t.Fatal(err) }
 var wg sync.WaitGroup
 for k:=0;k<16;k++{
 wg.Add(1)
 go func(){defer wg.Done()
  if got:=seEditionDefaults(); got!=seEditionDefaults() || !proto.Equal(got,&expected) { t.Error("defaults") }
  for _,e:=range []filedesc.Edition{filedesc.EditionProto2,filedesc.EditionProto3,filedesc.Edition2023,filedesc.Edition2024}{
    if f:=getFeatureSetFor(e);f==nil || f!=getFeatureSetFor(e){t.Error("edition",e)}
  }
 }()
 }
 wg.Wait()
}
''',True)
probe={**changes,str(fsdir/'se_pattern_test.go'):str(tp),str(pdir/'reflect/protodesc/se_editions_test.go'):str(draft)}
for root in (fsdir,pdir/'reflect/protodesc'):
 for f in root.glob('*_test.go'):probe[str(f)]=''
put(here/'dawn-check.json',json.dumps({'Replace':probe},indent=2))
print('overlay files',len(changes),'patterns',len(regex))
