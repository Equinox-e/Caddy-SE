from pathlib import Path
import subprocess as sp,sys,hashlib,shutil
m="github.com/caddyserver/certmagic"
d=Path(sys.argv[1]).resolve()
v=sp.check_output(["go","list","-m","-f","{{.Version}}",m],text=True).strip()
if v!="v0.25.3":raise ValueError(v)
src=Path(sp.check_output(["go","list","-m","-f","{{.Dir}}",m],text=True).strip())
file=src/"handshake.go"
if hashlib.sha256(file.read_bytes()).hexdigest()!="ce519ce031574272bb99dfe6dd93fee94f128c65a70a15702dbde95eb76b375a":
    raise ValueError("review certmagic source before continuing")
tmp=d/"cm"
shutil.copytree(src,tmp,copy_function=shutil.copyfile)
s=file.read_text(encoding="utf-8")
start=s.index("func (cfg *Config) selectCert(")
end=s.index("\n}",start)
body=s[start:end]
assert body.count('logger.Debug(')==5
body=body.replace('logger := cfg.Logger.Named("handshake")','debug := cfg.Logger.Core().Enabled(zap.DebugLevel)')
lines=body.split("\n")
out=[]
in_log=False
for line in lines:
    if line.lstrip().startswith("logger.Debug("):
        assert not in_log
        in_log=True
        indent=line[:line.index("logger")]
        out.append(indent+"if debug {")
        line=line.replace("logger.Debug(",'cfg.Logger.Named("handshake").Debug(')
    if in_log:
        out.append("\t"+line)
        if line.endswith("))"):
            out.append(indent+"}")
            in_log=False
    else:out.append(line)
assert not in_log
s=s[:start]+"\n".join(out)+s[end:]
start=s.index("func (cfg *Config) getCertDuringHandshake(")
end=s.index("\n\tname, err := cfg.getNameFromClientHello",start)
body=s[start:end]
logger='\tlogger := logWithRemote(cfg.Logger.Named("handshake"), hello)\n'
assert body.count(logger)==1
body=body.replace(logger+"\n","")
a=body.index('\t\tlogger.Debug("matched certificate in cache"')
b=body.index("\t\tif cert.managed",a)
body=body[:a]+'\t\tif cfg.Logger.Core().Enabled(zap.DebugLevel) {\n\t\t'+logger+''.join("\t"+line for line in body[a:b].splitlines(True))+'\t\t}\n'+body[b:]+'\n'+logger
(tmp/"handshake.go").write_bytes((s[:start]+body+s[end:]).encode())
sp.run(["gofmt","-w",tmp/"handshake.go"],check=True)
sp.run(["go","mod","edit","-modfile="+str(d/"gate.mod"),"-replace="+m+"=./"+tmp.relative_to(Path.cwd()).as_posix()],check=True)