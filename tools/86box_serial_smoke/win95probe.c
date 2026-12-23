#define WINVER 0x0400
#define _WIN32_WINNT 0x0400
#include <windows.h>
static HANDLE logf, port;
static unsigned len(const char *s){unsigned n=0;while(s[n])n++;return n;}
static void logstr(const char *s){DWORD n;WriteFile(logf,s,len(s),&n,0);FlushFileBuffers(logf);}
static void hex(DWORD v){char b[11]="0x00000000";int i;for(i=9;i>=2;i--){b[i]="0123456789ABCDEF"[v&15];v>>=4;}logstr(b);}
static void fail(const char *s){logstr("FAIL ");logstr(s);logstr(" error=");hex(GetLastError());logstr("\r\n");ExitProcess(1);}
static void cmd(const char *s){
  DWORD n,start; char ch; unsigned pos=0; const char *ok="\r\nOK\r\n";
  logstr("\r\nSEND ");logstr(s);logstr("\r\n");
  if(!WriteFile(port,s,len(s),&n,0)||n!=len(s))fail("write");
  start=GetTickCount();
  while(GetTickCount()-start<20000){
    if(!ReadFile(port,&ch,1,&n,0))fail("read");
    if(!n)continue;
    {DWORD w;WriteFile(logf,&ch,1,&w,0);}
    if(ch==ok[pos]){if(!ok[++pos]){FlushFileBuffers(logf);return;}}
    else pos=(ch=='\r')?1:0;
  }
  fail("no full OK");
}
void __stdcall start(void){
  DCB dcb; COMMTIMEOUTS t; DWORD ver,ms;
  logf=CreateFileA("C:\\COURIER.LOG",GENERIC_WRITE,FILE_SHARE_READ,0,CREATE_ALWAYS,FILE_ATTRIBUTE_NORMAL,0);
  if(logf==INVALID_HANDLE_VALUE)ExitProcess(2);
  logstr("Native Win32 Courier probe; GetVersion=");ver=GetVersion();hex(ver);logstr("\r\n");
  if((ver&255)!=4 || !(ver&0x80000000))fail("not Windows 9x");
  port=CreateFileA("COM1",GENERIC_READ|GENERIC_WRITE,0,0,OPEN_EXISTING,0,0);
  if(port==INVALID_HANDLE_VALUE)fail("COM1 open");
  dcb.DCBlength=sizeof(dcb);
  if(!GetCommState(port,&dcb))fail("GetCommState");
  dcb.BaudRate=9600;dcb.ByteSize=8;dcb.Parity=NOPARITY;dcb.StopBits=ONESTOPBIT;
  dcb.fBinary=TRUE;dcb.fParity=FALSE;dcb.fOutxCtsFlow=FALSE;dcb.fOutxDsrFlow=FALSE;dcb.fDtrControl=DTR_CONTROL_ENABLE;
  dcb.fDsrSensitivity=FALSE;dcb.fOutX=FALSE;dcb.fInX=FALSE;dcb.fRtsControl=RTS_CONTROL_ENABLE;
  dcb.fNull=FALSE;dcb.fAbortOnError=FALSE;
  if(!SetCommState(port,&dcb))fail("SetCommState");
  t.ReadIntervalTimeout=100;t.ReadTotalTimeoutMultiplier=0;t.ReadTotalTimeoutConstant=500;
  t.WriteTotalTimeoutMultiplier=0;t.WriteTotalTimeoutConstant=3000;
  if(!SetCommTimeouts(port,&t))fail("SetCommTimeouts");
  if(GetCommModemStatus(port,&ms)){logstr("Initial modem status=");hex(ms);logstr("\r\n");}
  PurgeComm(port,PURGE_RXCLEAR|PURGE_TXCLEAR);
  cmd("AT\r");cmd("ATI0\r");cmd("ATI3\r");cmd("ATI4\r");cmd("ATI7\r");cmd("ATS0?\r");cmd("AT\r");
  logstr("\r\nPASS seven complete native Windows COM1 exchanges\r\n");
  CloseHandle(port);CloseHandle(logf);ExitProcess(0);
}
