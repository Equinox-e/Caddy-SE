from pathlib import Path
import hashlib
def change(path,operations):
 p=Path(path)
 text=p.read_text()
 for count,key,new in operations:
  assert text.count(key)==count,(text.count(key),key)
  assert '#[cfg(test)]' in text[:text.index(key)]
  text=text.replace(key,new)
 p.write_bytes(text.encode())
 print('fixture',path,hashlib.sha256(p.read_bytes()).hexdigest())
key='            let (socket, _) = gateway.accept().await.unwrap();'
change('src/lib.rs',[(2,key,key+'\n            let router = Arc::new(ConnectionRouter::new(router, &socket, false).unwrap());'),(1,'front::classify(socket).await.unwrap();','front::classify(crate::se_tls::Wire::Raw(socket)).await.unwrap();')])
change('src/front.rs',[(1,'classify(receiver).await.unwrap();','classify(crate::se_tls::Wire::Raw(receiver)).await.unwrap();')])
