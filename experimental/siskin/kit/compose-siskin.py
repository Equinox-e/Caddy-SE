"""Apply startup allocation overlay over a previously built c15a37cb tree.
Run with: python compose.py <repo> <half-build-dir> <out> <name>
Target names are compact and any configured additional variants.
"""
from pathlib import Path
import hashlib,json,subprocess as sp,sys,os
root=Path(__file__).resolve().parent
repo,base,out=map(lambda s:Path(s).resolve(),sys.argv[1:4])
tag=sys.argv[4]
assert __debug__ and tag.isalpha()
cmd=repo/'cmd/bedolaga-caddy'
dst=out/tag
def sha(f):
 with f.open('rb') as src:return hashlib.file_digest(src,'sha256').hexdigest()
assert sha(base/'caddy-se')=='c15a37cbec5302fc27af55ca5d30abd760d812e1fec744c281f68631f7ccd8fc'
dst.mkdir(exist_ok=False)
os.chdir(cmd)
def one(s,a,b):
 assert s.count(a)==1,(a,s.count(a))
 return s.replace(a,b)
def put(name,s):
 p=dst/name
 with p.open('x',encoding='utf-8',newline='\n')as f:f.write(s)
 return p
def formatted(name,s):
 p=put(name,s)
 sp.run(['gofmt','-w',p],check=True)
 return p
def checked(path,h):
 assert sha(path)==h,(path.name,sha(path))
 return path.read_text('utf-8-sig')
mode='-modfile=./.se-assets-b0112d1f/late.mod'
html=Path(sp.check_output(['go','list',mode,'-f','{{.Dir}}','golang.org/x/net/html'],text=True).strip())
import shutil
assets=cmd/'.se-assets-b0112d1f'
sp.run([sys.executable,root/'finch-index.py'],check=True)
local=assets/'flow-net'
assert html.parent.name=='net@v0.55.0'
if not local.exists():
 src=html.parent
 assert not src.is_symlink() and not any(p.is_symlink() for p in src.rglob('*'))
 shutil.copytree(src,local,copy_function=shutil.copyfile)
 mod=(assets/'late.mod').read_text('utf-8-sig')
 assert 'replace golang.org/x/net ' not in mod
 with (assets/'flow.mod').open('x',encoding='utf-8',newline='\n')as f:
  f.write(mod+'\nreplace golang.org/x/net => ./.se-assets-b0112d1f/flow-net\n')
 shutil.copyfile(assets/'late.sum',assets/'flow.sum')
html=local/'html'
entities=html/'entity.go'
escape=html/'escape.go'
cli=cmd/'.se-assets-b0112d1f/cli-utils/usage/usage.go'
u=checked(cli,'961b8d690040254c488760ae4d95cca80f543349fa9ceb57eb15fa708f216a9a')
for val in (128525,127867):
 u=one(u,'html.UnescapeString("&#"+strconv.Itoa('+str(val)+')+";")',json.dumps(chr(val),ensure_ascii=False))
for m in ('html','strconv'):
 u=one(u,'\t"'+m+'"\n','')
u=formatted('usage.go',u)
e=checked(entities,'eca9e6cac4ddb939ddce98f64e9c2f16031accaead07f1bbce2f37991cd618bd')
e=one(e,'package html\n','package html\n\nimport "sync"\n')
e=one(e,'var entity = map[string]rune{','''var seEntityMaps = sync.OnceValues(func() (map[string]rune, map[string][2]rune) {
 entity := map[string]rune{''')
e=one(e,'var entity2 = map[string][2]rune{','entity2 := map[string][2]rune{')
e=formatted('entity.go',e+'\nreturn entity,entity2\n})\n')
esc=checked(escape,'2a16f2a9c639c44721cedfc634081f5835ddca15a07e52ca404973607d08cbde')
esc=one(esc,'\tentityName := string(s[1:i])','\tentity,entity2:=seEntityMaps()\n\tentityName := string(s[1:i])')
esc=formatted('escape.go',esc)
changes={str(cli):str(u),str(entities):str(e),str(escape):str(esc)}
if tag in ('siskin','siskinscan'):
 ar='siskin'
 archive=root/(ar+'.a')
 h=sha(archive)
 assert h==(root/(ar+'.sha256')).read_text('ascii').strip()
 lib=assets/('libaolab'+h[:14]+'.a')
 if not lib.exists():shutil.copyfile(archive,lib)
 assert sha(lib)==h
 def patch(entries):
  k,=[k for k in entries if Path(k).name=='se_xhttp.go']
  code=Path(entries[k]).read_text('utf-8-sig')
  code=one(code,'-laolab57a16d70248bb4','-laolab'+h[:14])
  code=one(code,'strings.Fields(routerDefaults)','strings.Fields(routerDefaults + "\\nCADDY_SE_EXPERIMENT_H2_JOIN_UPDATES=3\\nCADDY_SE_EXPERIMENT_XHTTP_INITIAL_KIB=512\\nCADDY_SE_EXPERIMENT_XHTTP_READY_FRAMES=8\\nCADDY_SE_EXPERIMENT_H2_ORIGIN_JOIN_32=1\\nCADDY_SE_EXPERIMENT_ORIGIN_RUN=1\\nCADDY_SE_EXPERIMENT_H2_GRPC_KIB=256\\nCADDY_SE_EXPERIMENT_H2_GRPC_BATCH=1\\n")')
  from worker_pine import web_policy
  code=web_policy(code)
  if not (dst/'se_xhttp.go').exists():formatted('se_xhttp.go',code)
  else:assert (dst/'se_xhttp.go').read_bytes()==sp.check_output(['gofmt'],input=code.encode())
  entries[k]=str(dst/'se_xhttp.go')
for overlay in ('overlay','test'):
 j=json.loads((base/(overlay+'.json')).read_bytes())
 p=j['Replace']
 assert all(Path(file).exists()for file in p.values() if file)
 assert not set(changes).intersection(p)
 p.update(changes)
 late=json.loads((root/'dawn-replace.json').read_text('utf-8-sig'))
 assert len(late)==10 and not set(late).intersection(p) and all(Path(v).is_file()for v in late.values())
 p.update(late)
 extra_table=json.loads((root/'finch.json').read_text('utf-8-sig'))['Replace']
 assert len(extra_table)==2 and not set(extra_table).intersection(p) and all(Path(v).is_file()for v in extra_table.values())
 p.update(extra_table)
 target,=[k for k in p if Path(k).name=='se_batch_linux.go']
 assert Path(p[target]).resolve()==base/'se_batch_linux.go'
 if not (dst/'se_batch_linux.go').is_file():
  sp.run([sys.executable,root/'relay_burst.py',base/'se_batch_linux.go',dst/'se_batch_linux.go','32'],check=True)
  sp.run([sys.executable,root/'relay_entrance.py',dst/'se_batch_linux.go'],check=True)
  sp.run([sys.executable,root/'attach_reverse.py',dst/'se_batch_linux.go'],check=True)
 route,=[k for k in p if Path(k).name=='se_route.go']
 if overlay=='overlay':
  old=dst/'se_batch_linux.go'
  before=dst/'before_pair.go'
  assert old.is_file()and old.resolve()==old and before.resolve().parent==dst and not before.exists()
  before.write_bytes(old.read_bytes())
  assert sha(old)==sha(before)=='1195bb60f94e3c7629d1b9968c46c8aecc41bd3969168d18bf1658f9f4c2b380'
  old.unlink()
  sp.run([sys.executable,root/'oriole_worker.py',p[route],before,dst],check=True)
 assert (dst/'se_batch_linux.go').is_file() and (dst/'se_route.go').is_file()
 p[target]=str(dst/'se_batch_linux.go')
 p[route]=str(dst/'se_route.go')
 if overlay=='test':
  qa=Path(target).parent/'se_pair_test.go'
  assert not qa.exists() and str(qa)not in p
  p[str(qa)]=str(root/'se_pair_test.go')
  qa=qa.with_name('se_return_test.go')
  assert not qa.exists() and str(qa) not in p
  p[str(qa)]=str(root/'se_return_test.go')
  qa=qa.with_name('se_oriole_test.go')
  assert not qa.exists() and str(qa) not in p
  p[str(qa)]=str(root/'se_oriole_test.go')
  check_path=Path(target).parent/'relay_burst_test.go'
  assert not check_path.exists() and str(check_path) not in p
  p[str(check_path)]=str(root/'relay_burst_test.go')

  extra=Path(target).parent/'relay_entrance_test.go'
  assert not extra.exists()and str(extra)not in p
  p[str(extra)]=str(root/'relay_entrance_test.go')
  eventcheck=Path(target).parent/'relay_scope_test.go'
  assert not eventcheck.exists() and str(eventcheck) not in p
  p[str(eventcheck)]=str(root/'relay_reverse_test.go')
 ldir=repo/'caddy-l4/layer4'
 entry=ldir/'app.go'
 assert str(entry) not in p
 code=checked(entry,'73d91515eec44e82e3271c8342e8373c5bf4aa3edb4d872bbca5a338bc3b0df9')
 if not (dst/'l4listener.go').exists():
  formatted('l4listener.go',one(code,'addr.ListenAll(a.ctx, net.ListenConfig{})','seAppListen(a.ctx,addr)'))
 p[str(entry)]=str(dst/'l4listener.go')
 for name in ['se_inherit_linux.go']+(['se_inherit_probe.go','se_inherit_mp_test.go'] if overlay=='test' else []):
  place=(ldir if not name.endswith('_test.go') else ldir.parent/'modules/l4proxy')/name
  assert str(place) not in p and not place.exists()
  p[str(place)]=str(root/name)

 process=repo/'caddy-core/cmd/commandfuncs.go'
 extra_src=process.parent/'se_afterboot.go'
 assert process.exists() and not extra_src.exists()
 assert str(process) not in p and str(extra_src) not in p
 original=checked(process,'a125644dd0bef8a190964d2403aaae3992d7759f93b0c22255dc5cdb5de85bb2')
 cut='\tlogger = nil //nolint:wastedassign,ineffassign\n\n\tselect {}'
 cooked=one(original,cut,cut.replace('select {}','seAfterBoot()\n\tselect {}'))
 if not (dst/'afterboot.go').exists():formatted('afterboot.go',cooked)
 p[str(process)]=str(dst/'afterboot.go')
 p[str(extra_src)]=str(root/'se_afterboot.go')

 entry=repo/'caddy-core/cmd/main.go'
 command=entry.parent/'se_command.go'
 assert not command.exists() and str(command)not in p and str(entry)not in p
 code=checked(entry,'3e05229ed9a1344669f90a5912349e507f272a220fae7fc3e790af3094f40a7f')
 edited=one(code,'defaultFactory.Build().Execute()', 'seCommandLine(os.Args).Execute()')
 if not (dst/'cmd_entry.go').exists():formatted('cmd_entry.go',edited)
 p[str(entry)]=str(dst/'cmd_entry.go')
 p[str(command)]=str(root/'se_siskin_cmd.go')
 repo_commands=entry.parent/'commands.go'
 assert repo_commands.is_file()and str(repo_commands)not in p
 code=repo_commands.read_text('utf-8-sig')
 key="defaultFactory.Use(func(rootCmd *cobra.Command) {\n\t\trootCmd.AddCommand(caddyCmdToCobra(cmd))"
 code=one(code,key,key.replace('defaultFactory.Use(','seRegisterOption(cmd.Name, '))
 if not (dst/'se_reg.go').exists():formatted('se_reg.go',code)
 p[str(repo_commands)]=str(dst/'se_reg.go')
 web=repo/'caddy-core/modules/caddyhttp'
 for name,checksum in [('server.go','2d9048677c65189d43962b5181a257cf7c092beb22e7af5d5e54a8b03544110a'),('app.go','6ab80807aa63fece15070fe82e66f5113336903c3aa0d0f26283b36bbf79035a')]:
  k=web/name
  assert str(k) not in p
  outname='web_'+name
  if not (dst/outname).exists():
   code=checked(k,checksum)
   if name=='server.go':
    code=one(code,'type Server struct {','type Server struct {\n SELocalTLS *LocalStaticTLS `json:"se_local_tls,omitempty"`')
   else:
    code=one(code,'ctx.Context = context.WithValue(oldContext, ServerCtxKey, srv)','if e:=srv.validateSELocal();e!=nil{return fmt.Errorf("%s: %w",srvName,e)}\n ctx.Context = context.WithValue(oldContext, ServerCtxKey, srv)')
    code=one(code,'useTLS := len(srv.TLSConnPolicies)','useTLS := srv.SELocalTLS!=nil || len(srv.TLSConnPolicies)')
    code=one(code,'ln = tls.NewListener(ln, tlsCfg)','''if srv.SELocalTLS!=nil {
       secure,wrapErr:=srv.SELocalTLS.wrap(ln)
       if wrapErr!=nil{_ = ln.Close();return wrapErr}
       ln=secure
      }else{ln = tls.NewListener(ln, tlsCfg)}''')
   formatted(outname,code)
  p[str(k)]=str(dst/outname)
 if not (dst/'site_linux.go').is_file():formatted('site_linux.go',one((root/'site_linux.go').read_text('utf-8-sig'),'ARCHIVEHASH',h[:14]))
 for t in (['site_linux.go','site_linux_test.go'] if overlay=='test' else ['site_linux.go']):
  path=web/t
  assert str(path) not in p and not path.exists()
  p[str(path)]=str((root if 'test' in t else dst)/t)
 if "ar" in globals():patch(p)
 put(overlay+'.json',json.dumps(j,indent=2))
# No unconditional initializer for test-only global maps is added to production.
payload={'Replace':{**changes,str(html/'se_tables_test.go'):str(root/'se_tables_test.go')}}
put('html.json',json.dumps(payload,indent=2))
