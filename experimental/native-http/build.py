"""Pinned native HTTP research build. Not part of default Caddy startup."""
from pathlib import Path
import argparse,hashlib,io,json,subprocess,tarfile,urllib.request
p=argparse.ArgumentParser();p.add_argument('--asan',action='store_true');p.add_argument('--test',action='store_true');p.add_argument('--tls',action='store_true',help='build the experimental OpenSSL TLS worker');p.add_argument('--tls-buffer-size',type=int,choices=(4096,16384,32768,65536),help='TLS I/O block size; default4096, total read budget remains65536');p.add_argument('--root',type=Path,default=Path(__file__).resolve().parent);a=p.parse_args();root=a.root.resolve();vendor=root/'llhttp-9.4.3'
if a.tls_buffer_size is not None and not a.tls:p.error('--tls-buffer-size requires --tls')
url='https://github.com/nodejs/llhttp/archive/refs/tags/release/v9.4.3.tar.gz';expected='1eb813c7437b31a87496a1cd3ed79f00746720f5e7e29c79b42c02cb69f36c39'
archive=root/'llhttp-9.4.3.tar.gz'
if not archive.exists():archive.write_bytes(urllib.request.urlopen(url,timeout=60).read())
data=archive.read_bytes()
if hashlib.sha256(data).hexdigest()!=expected:raise RuntimeError('Parser archive checksum mismatch')
if not vendor.exists():
 vendor.mkdir()
 with tarfile.open(fileobj=io.BytesIO(data),mode='r:gz') as t:
  for m in t.getmembers():
   parts=Path(m.name).parts[1:]
   if not parts:continue
   target=vendor.joinpath(*parts).resolve()
   if not target.is_relative_to(vendor):raise RuntimeError('Archive path escapes vendor directory')
   if m.isdir():target.mkdir(parents=True,exist_ok=True)
   elif m.isfile():target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(t.extractfile(m).read())
if hashlib.sha256((vendor/'LICENSE').read_bytes()).hexdigest()!='628168d68bb5a8a17e0bbefb3bd74e326e1edc20583d76f52f457c82c921867d':raise RuntimeError('Parser license mismatch')
mode='asan' if a.asan or a.test else 'release'
flags=['-O1','-g','-fsanitize=address,undefined'] if a.asan or a.test else ['-O3']
libraries=['-lz']
if a.tls:
 mode='tls-'+mode
 flags.append('-DNATIVE_HTTP_TLS')
 if a.tls_buffer_size is not None:
  mode+='-buffer'+str(a.tls_buffer_size)
  flags.append('-DNATIVE_HTTP_TLS_BUFFER_SIZE='+str(a.tls_buffer_size))
 libraries.extend(('-lssl','-lcrypto'))
elif not (a.asan or a.test):
 flags.append('-static')
out=root/'.build'/mode;out.mkdir(parents=True,exist_ok=True);objects=[]
with (out/'build.log').open('w') as log:
 for src in [root/'native-http.c',root/'native-http-server.c',root/'native-gzip.c',*sorted((vendor/'src').glob('*.c'))]:
  obj=out/(src.stem+'.o');args=['cc',*flags,'-std=c11','-Wall','-Wextra','-Werror','-I',str(vendor/'include')]+(['-Wno-unused-parameter'] if src.parent==vendor/'src' else [])+['-c',str(src),'-o',str(obj)];subprocess.run(args,check=True,stdout=log,stderr=subprocess.STDOUT);objects.append(str(obj))
 binary=root/('native-http-'+mode);subprocess.run(['cc',*flags,*objects,*libraries,'-o',str(binary)],check=True,stdout=log,stderr=subprocess.STDOUT)
if a.test:
 test_object=out/'test-native-http.o';subprocess.run(['cc',*flags,'-std=c11','-Wall','-Wextra','-Werror','-I',str(vendor/'include'),'-c',str(root/'test-native-http.c'),'-o',str(test_object)],check=True)
 test_binary=out/'test-native-http';subprocess.run(['cc',*flags,str(test_object),*[obj for obj in objects if Path(obj).name!='native-http-server.o'],*libraries,'-o',str(test_binary)],check=True);subprocess.run([str(test_binary)],check=True)
 timeout_object=out/'test-connect-timeout.o';subprocess.run(['cc',*flags,'-std=c11','-Wall','-Wextra','-Werror','-I',str(vendor/'include'),'-c',str(root/'test-connect-timeout.c'),'-o',str(timeout_object)],check=True)
 timeout_binary=out/'test-connect-timeout';subprocess.run(['cc',*flags,str(timeout_object),*[obj for obj in objects if Path(obj).name!='native-http-server.o'],*libraries,'-o',str(timeout_binary)],check=True);subprocess.run([str(timeout_binary)],check=True)
 listener_object=out/'test-listener.o';subprocess.run(['cc',*flags,'-std=c11','-Wall','-Wextra','-Werror','-I',str(vendor/'include'),'-c',str(root/'test-listener.c'),'-o',str(listener_object)],check=True)
 listener_binary=out/'test-listener';subprocess.run(['cc',*flags,str(listener_object),*[obj for obj in objects if Path(obj).name!='native-http-server.o'],*libraries,'-o',str(listener_binary)],check=True);subprocess.run([str(listener_binary)],check=True)
 io_budget_object=out/'test-io-budget.o';subprocess.run(['cc',*flags,'-std=c11','-Wall','-Wextra','-Werror','-I',str(vendor/'include'),'-c',str(root/'test-io-budget.c'),'-o',str(io_budget_object)],check=True)
 io_budget_binary=out/'test-io-budget';subprocess.run(['cc',*flags,str(io_budget_object),*[obj for obj in objects if Path(obj).name!='native-http-server.o'],*libraries,'-o',str(io_budget_binary)],check=True);subprocess.run([str(io_budget_binary)],check=True)
zlib_macros=subprocess.check_output(['cc','-dM','-E','-include','zlib.h','-'],input='',text=True)
zlib_version=next(line.split(maxsplit=2)[2].strip(chr(34)) for line in zlib_macros.splitlines() if line.startswith('#define ZLIB_VERSION '))
if not a.tls: zlib_static=Path(subprocess.check_output(['cc','-print-file-name=libz.a'],text=True).strip()).resolve()
manifest={'zlib_version':zlib_version,'mode':mode,'binary_sha256':hashlib.sha256(binary.read_bytes()).hexdigest(),'parser_archive_sha256':expected,'parser_url':url,'compiler':subprocess.check_output(['cc','--version'],text=True).splitlines()[0],'sources':{name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in ['native-http.c','native-http.h','native-http-server.c','native-gzip.c','native-gzip.h']}}
if a.tls:
 manifest['tls']='OpenSSL'
 manifest['tls_buffer_size']=a.tls_buffer_size or 4096
 manifest['read_budget_bytes']=65536
else:
 manifest['zlib_static_archive_sha256']=hashlib.sha256(zlib_static.read_bytes()).hexdigest()
(out/'manifest.json').write_text(json.dumps(manifest,indent=2));print(json.dumps(manifest,indent=2))
