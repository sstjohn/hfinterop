/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#include "common/ARDOPC.h"
#include "common/ardopcommon.h"
/* Logging never opens files. Only the declared stderr descriptor is available. */
int _zf_log_global_output_lvl=255;
void _zf_log_write(int lvl,const char *tag,const char *fmt,...) {}
void _zf_log_write_d(const char *func,const char *file,unsigned line,int lvl,const char *tag,const char *fmt,...) {}
void ardop_log_set_level_console(int n) {}
void ardop_log_set_level_file(int n) {}
int ardop_log_get_level_console(void) { return 255; }
int ardop_log_get_level_file(void) { return 255; }
void ardop_log_session_header(const char *s,time_t t) {}
void ardop_log_session_footer(void) {}
void ardop_log_enable_files(bool b) { if(b) abort(); }
int TCPHostInit(void) { abort(); }
void TCPHostPoll(void) { abort(); }
void WebguiInit(void) { abort(); }
void WebguiPoll(void) {}
void PollReceivedSamples(void) { abort(); }
int InitSound(void) { abort(); }
const char *PlatformSignalAbbreviation(int n) { return "signal"; }
int WriteDebugLog=0,ConsoleLogLevel=0;
char CaptureDevice[80]="bench",PlaybackDevice[80]="bench";
char *CaptureDevices=CaptureDevice,*PlaybackDevices=PlaybackDevice;
short InputNoiseStdDev=0;
int UseLeftRX=1,UseLeftTX=1,UseRightRX=0,UseRightTX=0;
unsigned char CurrentLevel=0;
unsigned int PKTLEDTimer=0;
int TCPControlSock=-1,TCPDataSock=-1,WebGuiNumConnected=0;
void DrawAxes(int q,char *m) {}
void DrawDecode(char *s) {}
void DrawRXFrame(int state,const char *s) {}
void DrawTXFrame(const char *s) {}
void DrawTXMode(const char *s) {}
void clearDisplay(void) {}
void updateDisplay(void) {}
void mySetPixel(unsigned char x,unsigned char y,unsigned int c) {}
void printtick(char *s) {}
int SendtoGUI(char t,unsigned char *s,int n) { return 0; }
void SetLED(int n,int v) {}
void StartTxWav(void) { abort(); }
BOOL WriteCOMBlock(HANDLE h,char *b,int n) { abort(); }
void _zf_log_write_mem(int lvl,const char *tag,const void *d,unsigned n,const char *fmt,...) {}
bool ardop_log_is_enabled_files(void) { return false; }
bool ardop_log_set_directory(const char *s) { abort(); }
void ardop_log_set_port(uint16_t p) { if(p)abort(); }
void ardop_log_start(bool b) { if(b)abort(); }
