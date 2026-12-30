def configs():
 user=str(uuid.uuid4())
 trojan=str(uuid.uuid4())
 pair=cmd(base/'xray','x25519')
 private=re.search(r'PrivateKey:\s*(\S+)',pair)[1]
 public=re.search(r'Password \(PublicKey\):\s*(\S+)',pair)[1]
 sid=os.urandom(8).hex()
 cert=str(base/'ec.pem')
 key=str(base/'eckey.pem')
 log={'loglevel':'error','access':'none'}
 server=dict(log=log,inbounds=[],outbounds=[{'protocol':'freedom','settings':{'finalRules':[{'action':'allow','network':'tcp','ip':['127.0.0.1/32'],'port':'7675'}]}}])
 client=dict(log=log,inbounds=[],outbounds=[],routing=dict(rules=[]))
 for i,proto in enumerate(['xhttp','grpc','vision','trojan']):
  protocol='trojan' if i==3 else 'vless'
  usercfg={'id':user}
  if i==2:usercfg['flow']='xtls-rprx-vision'
  incoming={'clients':[usercfg],'decryption':'none'}
  outgoing={'vnext':[{'address':'127.0.0.1','port':7673,'users':[dict(usercfg,encryption='none')]}]}
  if i==3:
   incoming={'clients':[{'password':trojan}]}
   outgoing={'servers':[dict(address='127.0.0.1',port=7673,password=trojan)]}
  if i<2:
   sv={'network':'xhttp','security':'none','xhttpSettings':{'path':'/transport.js','mode':('stream-one' if mode in transport else mode)}} if i==0 else {'network':'grpc','security':'none','grpcSettings':{'serviceName':'grpc'}}
   cl=dict(sv,security='tls',tlsSettings={'serverName':'localhost','alpn':['h2']})
  elif i==2:
   sv=dict(network='tcp',security='reality',realitySettings=dict(dest='127.0.0.1:7679',serverNames=['vision.test'],privateKey=private,shortIds=[sid]))
   cl=dict(network='tcp',security='reality',realitySettings=dict(serverName='vision.test',fingerprint='chrome',password=public,shortId=sid))
  else:
   sv=dict(network='tcp',security='tls',tlsSettings=dict(certificates=[dict(certificateFile=cert,keyFile=key)],alpn=['h2','http/1.1']))
   cl=dict(network='tcp',security='tls',tlsSettings=dict(serverName='trojan.test',alpn=['h2','http/1.1']))
  if i<2:
   cl=dict(sv,security='reality',realitySettings=dict(serverName='vision.test',fingerprint='chrome',password=public,shortId=sid))
  if i==2:incoming['fallbacks']=[dict(dest=7671)]
  if i==3:incoming['fallbacks']=[dict(dest=7668)]
  if i>=2:sv['sockopt']={'acceptProxyProtocol':True}
  incoming['clients'][0]['email']=proto+'@test.invalid'
  server['inbounds'].append(dict(tag=proto,listen='127.0.0.1',port=[7676,7677,7678,7674][i],protocol=protocol,settings=incoming,streamSettings=sv))
  client['inbounds'].append(dict(tag=proto,listen='127.0.0.1',port=7680+i,protocol='socks',settings=dict(auth='noauth',udp=False)))
  client['outbounds'].append(dict(tag=proto,sendThrough='127.0.0.'+str(i+2),protocol=protocol,settings=outgoing,streamSettings=cl))
  client['routing']['rules'].append(dict(type='field',inboundTag=[proto],outboundTag=proto))
 server['outbounds'][0]['tag']='echo'
 server['log']=dict(loglevel='error',access='/tmp/bench-access.log')
 server['stats']={}
 server['policy']=dict(levels={'0':dict(statsUserOnline=True,statsUserUplink=True,statsUserDownlink=True)},system=dict(statsInboundUplink=True,statsOutboundUplink=True,statsInboundDownlink=True,statsOutboundDownlink=True))
 for entry in server['inbounds']:
  entry['sniffing']=dict(enabled=True,routeOnly=True,destOverride=['http','tls','quic'])
 write('serverT.json',server)
 for j,path in [(2,'/tmp/l4/vision.sock'),(3,'/tmp/l4/trojan.sock')]:
  entry=server['inbounds'][j]
  entry['listen']=path
  entry.pop('port')
  assert entry['streamSettings']['sockopt']['acceptProxyProtocol']
 write('server.json',server)
 write('client.json',client)
 tls={'certificates':{'load_files':[{'certificate':cert,'key':key}]}}
 def passthrough(name,port):
  return {'match':[{'tls':{'sni':[name]}}],'handle':[{'handler':'proxy','upstreams':[{'dial':['127.0.0.1:'+str(port)]}]}]}
 def web(port,routes):
  return dict(listen=['127.0.0.1:'+str(port)],protocols=['h1','h2'],tls_connection_policies=[dict(alpn=['h2','http/1.1'])],automatic_https={'disable':True},routes=routes)
 for kind in ['S','C']:
  via_uds=True if kind=='S' else False
  routes=[passthrough(name,port) for name,port in [('vision.test',7679),('vision.test',7678),('trojan.test',7674),('site.test',7667)]]
  routes[0]['match'][0]['tls']['alpn']=['acme-tls/1']
  for j,leaf in [(1,'vision'),(2,'trojan')]:
   handler=routes[j]['handle'][0]
   handler['proxy_protocol']='v2'
   if via_uds:handler['upstreams'][0]['dial']=['unix//tmp/l4/'+leaf+'.sock']
  routes.append({'handle':[dict(handler='close')]})
  static=[{'handle':[dict(handler='static_response',body='unified',status_code=200)]}]
  def plain(p,r):
   return dict(listen=['127.0.0.1:'+str(p)],protocols=['h1','h2c'],automatic_https={'disable':True},routes=r)
  servers={'site':web(7679,static),'tls2':web(7667,static),'local':plain(7668,static),'web':plain(7666,static)}
  apps={'tls':tls,'layer4':{'servers':{'front':dict(listen=['127.0.0.1:7673'],matching_timeout=5000000000,routes=routes)}},'http':dict(servers=servers)}
  if kind=='S':
   apps['se_xhttp']=dict(listen='127.0.0.1:7671',grpc='127.0.0.1:7677',xhttp='127.0.0.1:7676',fallback='127.0.0.1:7669',grpc_prefix='/grpc/',xhttp_path='/transport.js')
   servers['svc']=plain(7669,static)
  else:
   paths=[]
   for match,port in [(['/grpc/*'],7677),(['/transport.js','/transport.js/*'],7676)]:
    handler={'handler':'reverse_proxy','transport':{'protocol':'http','versions':['h2c','2']},'upstreams':[{'dial':'127.0.0.1:'+str(port)}],'flush_interval':-1}
    paths.append({'match':[{'path':match}],'handle':[handler]})
   servers['svc']=plain(7671,paths+static)
  write(kind+'.json',{'admin':{'disabled':True},'apps':apps})
