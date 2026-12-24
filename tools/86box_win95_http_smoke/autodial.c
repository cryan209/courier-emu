#define WINVER 0x0400
#define _WIN32_WINNT 0x0400
#include <windows.h>
#include <winsock.h>
#include <ras.h>
#include <stddef.h>
static HANDLE logf;
static unsigned slen(const char*s){unsigned n=0;while(s[n])n++;return n;}
static void logstr(const char*s){DWORD n;WriteFile(logf,s,slen(s),&n,0);FlushFileBuffers(logf);}
static void hex(DWORD v){char b[11]="0x00000000";int i;for(i=9;i>=2;i--){b[i]="0123456789ABCDEF"[v&15];v>>=4;}logstr(b);}
static int wait_sock(SOCKET sock,int wr,int secs){fd_set a;struct timeval t;FD_ZERO(&a);FD_SET(sock,&a);t.tv_sec=secs;t.tv_usec=0;return select(0,wr?0:&a,wr?&a:0,0,&t);}
static SOCKET connect_test(){
 SOCKET sock=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);
 struct sockaddr_in addr; u_long nb=1; int err=0,size=sizeof(err),buf=8192;
 if(sock==INVALID_SOCKET)return sock;
 ioctlsocket(sock,FIONBIO,&nb);
 setsockopt(sock,SOL_SOCKET,SO_RCVBUF,(char*)&buf,sizeof(buf));
 addr.sin_family=AF_INET;addr.sin_port=htons(8080);addr.sin_addr.s_addr=inet_addr("192.0.2.1");
 if(connect(sock,(struct sockaddr*)&addr,sizeof(addr))==SOCKET_ERROR){
  if(WSAGetLastError()!=WSAEWOULDBLOCK||wait_sock(sock,1,8)<=0||getsockopt(sock,SOL_SOCKET,SO_ERROR,(char*)&err,&size)!=0||err!=0){closesocket(sock);return INVALID_SOCKET;}
 }
 nb=0;ioctlsocket(sock,FIONBIO,&nb);return sock;
}
static int download(const char *request,const char *file,DWORD expected){
 SOCKET sock; HANDLE dst; DWORD start,end,w,total=0;int n,i,header=1,pos=0,got=0;char b[2048],h[256];DWORD until=GetTickCount()+300000;
 do {sock=connect_test();if(sock==INVALID_SOCKET)Sleep(2000);}while(sock==INVALID_SOCKET&&(LONG)(until-GetTickCount())>0);
 if(sock==INVALID_SOCKET){logstr("connect failed\r\n");return 0;}
 dst=CreateFileA(file,GENERIC_WRITE,FILE_SHARE_READ,0,CREATE_ALWAYS,FILE_ATTRIBUTE_NORMAL,0);
 if(dst==INVALID_HANDLE_VALUE){closesocket(sock);return 0;}
 start=GetTickCount(); if(send(sock,request,slen(request),0)!=(int)slen(request)){CloseHandle(dst);closesocket(sock);return 0;}
 while(total<expected){
  if(wait_sock(sock,0,45)<=0)break;
  n=recv(sock,b,sizeof(b),0);if(n<=0)break;
  i=0;
  if(header){for(;i<n&&header;i++){
   if(pos<sizeof(h)-1)h[pos++]=b[i];
   if(b[i]=="\r\n\r\n"[got])got++;else got=b[i]=='\r'?1:0;
   if(got==4){header=0;h[pos]=0;logstr(h);if(pos<12||h[9]!='2'||h[10]!='0'||h[11]!='0'){CloseHandle(dst);closesocket(sock);return 0;}}
  }}
  if(!header&&n>i){if(!WriteFile(dst,b+i,n-i,&w,0)||w!=(DWORD)(n-i))break;total+=w;FlushFileBuffers(dst);}
 }
 end=GetTickCount();closesocket(sock);CloseHandle(dst);
 logstr(file);logstr(" bytes=");hex(total);logstr(" elapsed_ms=");hex(end-start);logstr(total==expected?" PASS\r\n":" FAIL\r\n");
 return total==expected;
}
/* Import the legacy Win95 RAS entry points dynamically. The modern MinGW
 * header includes NT-only trailing fields; use the original ANSI layout. */
typedef DWORD (WINAPI *dial_t)(void*,LPCSTR,LPRASDIALPARAMSA,DWORD,void*,LPHRASCONN);
typedef DWORD (WINAPI *hang_t)(HRASCONN);
static RASDIALPARAMSA params;
static HRASCONN link;
static hang_t hang;
static void copystr(char *dst,const char *src){while((*dst++=*src++)){}}
static int dial_lab(void){
 HMODULE dll=LoadLibraryA("RASAPI32.DLL"); dial_t dial; DWORD rc,begin;
 if(!dll){logstr("RASAPI32 missing\r\n");return 0;}
 dial=(dial_t)GetProcAddress(dll,"RasDialA");hang=(hang_t)GetProcAddress(dll,"RasHangUpA");
 if(!dial||!hang){logstr("RAS entry point missing\r\n");return 0;}
 params.dwSize=(DWORD)offsetof(RASDIALPARAMSA,dwSubEntry);
 copystr(params.szEntryName,"courier lab");
 copystr(params.szPhoneNumber,"5551234"); /* isolated test line only */
 copystr(params.szUserName,"ppp");copystr(params.szPassword,"ppp");
 logstr("RasDialA legacy size=");hex(params.dwSize);logstr("\r\n");
 begin=GetTickCount();rc=dial(0,0,&params,0,0,&link);
 if(rc==632&&!link){
  params.dwSize=sizeof(params);
  logstr("Legacy size rejected, trying extended layout=");hex(params.dwSize);logstr("\r\n");
  rc=dial(0,0,&params,0,0,&link);
 }
 logstr("RasDialA result=");hex(rc);logstr(" elapsed_ms=");hex(GetTickCount()-begin);logstr("\r\n");
 if(rc){if(link)hang(link);return 0;}
 return 1;
}
void __stdcall start(void){
 WSADATA wd;int ok1,ok2;
 logf=CreateFileA("C:\\HTTPTEST.LOG",GENERIC_WRITE,FILE_SHARE_READ,0,CREATE_ALWAYS,FILE_ATTRIBUTE_NORMAL,0);
 if(logf==INVALID_HANDLE_VALUE)ExitProcess(2);
 logstr("Win95 native Winsock HTTP download test\r\n");
 Sleep(10000);
 if(!dial_lab()){logstr("DIAL FAILED\r\n");CloseHandle(logf);ExitProcess(4);}
 if(WSAStartup(MAKEWORD(1,1),&wd)){logstr("WSAStartup failed\r\n");ExitProcess(3);}
 Sleep(1000);
 ok1=download("GET /16k.bin HTTP/1.0\r\nHost: 192.0.2.1\r\n\r\n","C:\\FILE16.BIN",16384);
 ok2=download("GET /64k.bin HTTP/1.0\r\nHost: 192.0.2.1\r\n\r\n","C:\\FILE64.BIN",65536);
 WSACleanup();Sleep(1500);logstr("RasHangUpA result=");hex(hang(link));logstr("\r\n");logstr(ok1&&ok2?"BOTH DOWNLOADS COMPLETE\r\n":"DOWNLOAD FAILURE\r\n");CloseHandle(logf);ExitProcess(ok1&&ok2?0:1);
}
