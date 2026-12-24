from http.server import BaseHTTPRequestHandler, HTTPServer
import threading,hashlib,time,struct
from usernet import UserNetwork,TcpFlow,parse_ipv4,parse_tcp,tcp_mss_option,SYN,ACK,RST,PROTO_TCP
HOST=bytes([192,0,2,1])
class LabNet(UserNetwork):
 def __init__(self,out):
  super().__init__(mtu=1500,local_address='',resolvers=[])
  self.out=out;self.served=0;self.last_get=0
  files={'/16k.bin':hashlib.shake_256(b'courier-win95-16k-v1').digest(16384),'/64k.bin':hashlib.shake_256(b'courier-win95-64k-v1').digest(65536)}
  for path,data in files.items():(out/path[1:]).write_bytes(data)
  outer=self
  class Handler(BaseHTTPRequestHandler):
   def do_GET(self):
    data=files.get(self.path)
    if data is None:self.send_error(404);return
    self.send_response(200);self.send_header('Content-Length',str(len(data)));self.send_header('Content-Type','application/octet-stream');self.end_headers();self.wfile.write(data);self.wfile.flush()
    outer.served+=1;outer.last_get=time.monotonic()
    print('HTTP GET',self.path,len(data),hashlib.sha256(data).hexdigest(),flush=True)
  self.server=HTTPServer(('127.0.0.1',0),Handler)
  self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
 def deliver(self,packet):
  parsed=parse_ipv4(packet)
  if not parsed or parsed[1]!=HOST or parsed[2]!=PROTO_TCP:self.refused+=1;return
  tcp=parse_tcp(parsed[3])
  if not tcp or tcp['dport']!=8080:self.refused+=1;return
  super().deliver(packet)
 def _deliver_tcp(self,source,destination,payload):
  tcp=parse_tcp(payload);key=(source,tcp['sport'],destination,tcp['dport'])
  flow=self.tcp.get(key)
  if flow is None:
   if not tcp['flags']&SYN:self._reset(source,destination,tcp);return
   mapped=(source,tcp['sport'],bytes([127,0,0,1]),self.server.server_port)
   mss=min(tcp_mss_option(tcp['options']) or 536,self.mtu-40)
   flow=TcpFlow(self,mapped,tcp['seq'],mss,min(tcp['window'],8192),self.mtu-40)
   flow.key=key;flow.remote=destination;flow.remote_port=tcp['dport']
   self.tcp[key]=flow;self.flows_opened+=1
   if flow.state=='failed':flow.emit(RST|ACK);del self.tcp[key];return
   self._adopt(flow,flow.socket);flow.service(time.monotonic());return
  tcp['window']=min(tcp['window'],8192)
  flow.on_segment(tcp)
 def close(self):
  super().close();self.server.shutdown();self.server.server_close()
