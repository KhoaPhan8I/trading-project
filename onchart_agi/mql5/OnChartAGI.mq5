//+------------------------------------------------------------------+
//|                                                   OnChartAGI.mq5 |
//|  100% ON-CHART AGI auto-trading control center (MT5 + FCC brain)  |
//|  - CCanvas premium panel (HUD, council votes, gauge, sparkline)   |
//|  - On-chart buttons: AUTO / COUNCIL / CLOSE ALL / PAPER-LIVE      |
//|  - Localhost bridge (onchart_agi/bridge) -> FCC gateway :8082     |
//|  - PAPER mode by default; LIVE requires double confirmation       |
//|  - Deterministic risk caps enforced by bridge + this EA           |
//+------------------------------------------------------------------+
#property copyright "ON-CHART AGI"
#property link      "http://127.0.0.1:8099"
#property version   "1.00"
#property strict

#include <Trade\Trade.mqh>
#include "AGIPanel.mqh"

//--- inputs -------------------------------------------------------
input string          InpBridgeURL          = "http://127.0.0.1:8099"; // Bridge URL (localhost)
input ENUM_TIMEFRAMES InpTF                 = PERIOD_CURRENT;          // Timeframe (CURRENT = chart TF)
input int             InpCycleSeconds       = 60;                      // Decision cycle interval (seconds)
input int             InpBars               = 120;                     // Closed bars sent to council
input bool            InpStartAuto          = true;                    // Start with AUTO enabled
input bool            InpTriggerOnNewBar    = true;                    // Run cycle on new closed bar
input int             InpPanelX             = 16;                      // Panel X (pixels)
input int             InpPanelY             = 24;                      // Panel Y (pixels)
input double          InpScale              = 0.0;                     // UI scale (0 = auto by DPI)
input string          InpFont               = "Segoe UI";              // UI font
input double          InpMaxRiskPct         = 0.5;                     // Max risk per trade (% equity)
input double          InpDailyLossStopPct   = 3.0;                     // Daily loss stop (%)
input int             InpMaxPositions       = 2;                       // Max open positions (ours)
input int             InpMaxSpreadPoints    = 60;                      // Max spread filter (points)
input long            InpMagic              = 20261224;                // Magic number (ON-CHART AGI)
input int             InpHttpTimeoutMs      = 5000;                    // HTTP timeout (ms)
input string          InpNewsNote           = "";                      // Optional news/context note for council

//--- globals ------------------------------------------------------
#define AGI_OBJ_PREFIX "OAGI_"
#define AGI_EQ_MAX     240

CAGIPanel          g_panel;
AGIPanelState      g_state;
AGITradeVerdict    g_verdict;
CTrade             g_trade;

bool               g_auto                = true;
bool               g_live                = false;
bool               g_collapsed           = false;
bool               g_running             = false;
bool               g_bridge_online       = false;
bool               g_fcc_healthy         = false;
bool               g_has_verdict         = false;
long               g_last_seq            = 0;
bool               g_first_poll          = true;
string             g_last_processed_id   = "";
string             g_fcc_model           = "";
string             g_status_msg          = "";
int                g_http_error          = 0;
datetime           g_next_cycle_at       = 0;
datetime           g_last_bar_time       = 0;
datetime           g_last_poll_at        = 0;
datetime           g_last_eq_sample_at   = 0;
datetime           g_last_render_at      = 0;
datetime           g_confirm_until       = 0;
string             g_confirm_btn         = "";

AGIFeedItem        g_feed[AGI_PANEL_FEED_MAX];
int                g_feed_count          = 0;
double             g_eq[AGI_EQ_MAX];
int                g_eq_count            = 0;

int                g_day_key             = -1;
double             g_day_start_equity    = 0.0;
int                g_trades_today        = 0;

struct AGIPaperPosition
  {
   bool     active;
   string   side;
   double   entry;
   double   sl;
   double   tp;
   double   lot;
   datetime open_time;
   string   decision_id;
   string   regime;
  };

AGIPaperPosition   g_paper;
string             g_overlay_sig         = "";
string             g_live_tickets_sig    = "";
double             g_last_overlay_ts     = 0;

//--- forward declarations ----------------------------------------
string  TFName();
ENUM_TIMEFRAMES ActiveTF();
string  EscapeJson(const string s);
double  PriceValuePerUnit();
double  SpreadPoints();
int     CountOurPositions();
double  OurFloatingPnl();
double  DailyLossPct();
void    PushLocalFeed(const string level,const string text);
bool    PostEvent(const string level,const string text);
string  BuildSnapshotJson(const bool request_cycle);
bool    SendContext(const bool request_cycle);
void    ProcessNewVerdict();
void    PollBridge();
void    RefreshState();
void    DrawOverlays(const bool force=false);
void    ExecuteDecision();
bool    CanExecuteNow(string &reason);
void    OpenPaper(const string side,const double sl,const double tp,const double lot,const string id,const string regime);
void    ClosePaper(const string reason,const double price_override=0.0);
void    ManagePaperOnTick();
void    CloseAllPositions();
void    LiveExecute(const string action,const double lot,const double sl,const double tp);
void    CloseAllOurLive(const string reason);
void    TrackLiveClosed();
void    HandleButton(const string short_name);
void    UpdateDailyState();
void    SampleEquity();

//+------------------------------------------------------------------+
int OnInit()
  {
   g_trade.SetExpertMagicNumber(InpMagic);
   g_trade.SetDeviationInPoints(50);
   g_trade.LogLevel(LOG_LEVEL_ERRORS);
   g_trade.SetTypeFillingBySymbol(_Symbol);

   g_auto=InpStartAuto;
   g_live=false;          // always start PAPER — LIVE requires double confirmation
   g_collapsed=false;
   g_paper.active=false;
   g_has_verdict=false;
   g_verdict.Reset();
   g_state.verdict.Reset();

   int dpi=96;
   double sc=InpScale;
   if(sc<=0.0)
     {
      int screen_dpi=(int)TerminalInfoInteger(TERMINAL_SCREEN_DPI);
      if(screen_dpi>0)
         dpi=screen_dpi;
      sc=(double)dpi/96.0;
      if(sc<1.0) sc=1.0;
      if(sc>1.8) sc=1.8;
     }

   if(!g_panel.Create(AGI_OBJ_PREFIX,InpPanelX,InpPanelY,sc,InpFont))
     {
      Print("[OnChartAGI] Không tạo được CCanvas panel: ",GetLastError());
      return(INIT_FAILED);
     }
   ChartSetInteger(0,CHART_EVENT_OBJECT_CREATE,false);
   ChartSetInteger(0,CHART_EVENT_MOUSE_MOVE,true);
   UpdateDailyState();
   SampleEquity();
   RefreshState();
   g_panel.Render(g_state,(int)ChartGetInteger(0,CHART_WIDTH_IN_PIXELS),(int)ChartGetInteger(0,CHART_HEIGHT_IN_PIXELS));
   EventSetTimer(1);
   g_next_cycle_at=TimeLocal();  // trigger first council cycle immediately if AUTO
   Print("[OnChartAGI] Khởi động trên ", _Symbol, " ", TFName(), " — bridge=", InpBridgeURL, " — chế độ mặc định PAPER");
   return(INIT_SUCCEEDED);
  }

//+------------------------------------------------------------------+
void OnDeinit(const int reason)
  {
   EventKillTimer();
   g_panel.Destroy();
   int total=ObjectsTotal(0,-1,-1);
   for(int i=total-1;i>=0;i--)
     {
      string name=ObjectName(0,i,-1);
      if(StringFind(name,AGI_OBJ_PREFIX)==0)
         ObjectDelete(0,name);
     }
   ChartRedraw(0);
  }

//+------------------------------------------------------------------+
string TFName()
  {
   ENUM_TIMEFRAMES tf=ActiveTF();
   string s=EnumToString(tf);
   if(StringFind(s,"PERIOD_")==0)
      s=StringSubstr(s,7);
   return s;
  }

//+------------------------------------------------------------------+
ENUM_TIMEFRAMES ActiveTF()
  {
   if(InpTF==PERIOD_CURRENT)
      return (ENUM_TIMEFRAMES)Period();
   return InpTF;
  }

//+------------------------------------------------------------------+
string EscapeJson(const string s)
  {
   string out="";
   int n=StringLen(s);
   for(int i=0;i<n;i++)
     {
      ushort c=StringGetCharacter(s,i);
      if(c=='"' || c=='\\')
         out+=" ";
      else if(c=='\n' || c=='\r' || c=='\t')
         out+=" ";
      else
         out+=ShortToString(c);
     }
   return out;
  }

//+------------------------------------------------------------------+
double PriceValuePerUnit()
  {
   double tv=SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_VALUE);
   double ts=SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_SIZE);
   if(tv>0 && ts>0)
      return tv/ts;
   double cs=SymbolInfoDouble(_Symbol,SYMBOL_TRADE_CONTRACT_SIZE);
   if(cs>0)
      return cs;
   return 100.0;
  }

//+------------------------------------------------------------------+
double SpreadPoints()
  {
   long sp=SymbolInfoInteger(_Symbol,SYMBOL_SPREAD);
   return (double)sp;
  }

//+------------------------------------------------------------------+
bool IsOurPosition()
  {
   if(PositionGetString(POSITION_SYMBOL)!=_Symbol)
      return false;
   return (PositionGetInteger(POSITION_MAGIC)==InpMagic);
  }

//+------------------------------------------------------------------+
int CountOurPositions()
  {
   int cnt=0;
   int total=PositionsTotal();
   for(int i=0;i<total;i++)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0)
         continue;
      if(IsOurPosition())
         cnt++;
     }
   return cnt;
  }

//+------------------------------------------------------------------+
double OurFloatingPnl()
  {
   double pnl=0.0;
   int total=PositionsTotal();
   for(int i=0;i<total;i++)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0)
         continue;
      if(IsOurPosition())
         pnl+=PositionGetDouble(POSITION_PROFIT)+PositionGetDouble(POSITION_SWAP);
     }
   return pnl;
  }

//+------------------------------------------------------------------+
double PaperFloatingPnl()
  {
   if(!g_paper.active)
      return 0.0;
   double bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
   if(bid<=0 || ask<=0)
      return 0.0;
   double px=(g_paper.side=="BUY") ? bid : ask;
   double dir=(g_paper.side=="BUY") ? 1.0 : -1.0;
   return (px-g_paper.entry)*dir*g_paper.lot*PriceValuePerUnit();
  }

//+------------------------------------------------------------------+
void UpdateDailyState()
  {
   MqlDateTime dt;
   TimeToStruct(TimeCurrent(),dt);
   int key=dt.year*10000+dt.mon*100+dt.day;
   if(key!=g_day_key)
     {
      g_day_key=key;
      g_day_start_equity=AccountInfoDouble(ACCOUNT_EQUITY);
      g_trades_today=0;
     }
   if(g_day_start_equity<=0)
      g_day_start_equity=AccountInfoDouble(ACCOUNT_EQUITY);
  }

//+------------------------------------------------------------------+
double DailyLossPct()
  {
   UpdateDailyState();
   double eq=AccountInfoDouble(ACCOUNT_EQUITY);
   if(g_day_start_equity<=0)
      return 0.0;
   double loss=(g_day_start_equity-eq)/g_day_start_equity*100.0;
   if(loss<0) loss=0.0;
   return loss;
  }

//+------------------------------------------------------------------+
void PushLocalFeed(const string level,const string text)
  {
   int n=StringLen(text);
   string t=text;
   if(n>140) t=StringSubstr(text,0,139)+"…";
   if(g_feed_count>=AGI_PANEL_FEED_MAX)
     {
      for(int i=0;i<AGI_PANEL_FEED_MAX-1;i++)
         g_feed[i]=g_feed[i+1];
      g_feed_count=AGI_PANEL_FEED_MAX-1;
     }
   g_feed[g_feed_count].time=TimeToString(TimeLocal(),TIME_SECONDS);
   g_feed[g_feed_count].level=level;
   g_feed[g_feed_count].text=t;
   g_feed_count++;
  }

//+------------------------------------------------------------------+
bool PostEvent(const string level,const string text)
  {
   string url=InpBridgeURL+"/api/v1/event";
   string body=StringFormat("{\"level\":\"%s\",\"text\":\"%s\",\"symbol\":\"%s\"}",
                            EscapeJson(level),EscapeJson(text),EscapeJson(_Symbol));
   string resp="",headers="";
   int code=0;
   bool ok=AGIHttpRequest("POST",url,body,3000,resp,headers,code);
   return ok;
  }

//+------------------------------------------------------------------+
void SampleEquity()
  {
   double eq=AccountInfoDouble(ACCOUNT_EQUITY)+PaperFloatingPnl();
   if(g_eq_count>=AGI_EQ_MAX)
     {
      for(int i=0;i<AGI_EQ_MAX-1;i++)
         g_eq[i]=g_eq[i+1];
      g_eq_count=AGI_EQ_MAX-1;
     }
   g_eq[g_eq_count]=eq;
   g_eq_count++;
  }

//+------------------------------------------------------------------+
bool CanExecuteNow(string &reason)
  {
   reason="";
   if(!g_bridge_online)
     {
      reason="bridge offline";
      return false;
     }
   if(DailyLossPct()>=InpDailyLossStopPct)
     {
      reason=StringFormat("daily loss stop %.2f%% >= %.2f%%",DailyLossPct(),InpDailyLossStopPct);
      return false;
     }
   if(SpreadPoints()>InpMaxSpreadPoints)
     {
      reason=StringFormat("spread %.0f > %d",SpreadPoints(),InpMaxSpreadPoints);
      return false;
     }
   if(CountOurPositions()+(g_paper.active?1:0)>=InpMaxPositions)
     {
      reason="max positions reached";
      return false;
     }
   return true;
  }

//+------------------------------------------------------------------+
string BuildSnapshotJson(const bool request_cycle)
  {
   double bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
   ENUM_TIMEFRAMES tf=ActiveTF();
   MqlRates rates[];
   ArraySetAsSeries(rates,false);
   int want=InpBars;
   if(want<30) want=30;
   if(want>400) want=400;
   int copied=CopyRates(_Symbol,tf,1,want,rates);
   if(copied<0) copied=0;
   string bars_json="";
   datetime last_bar_time=0;
   for(int i=0;i<copied;i++)
     {
      if(i>0) bars_json+=",";
      bars_json+=StringFormat("{\"t\":%d,\"o\":%s,\"h\":%s,\"l\":%s,\"c\":%s,\"v\":%d}",
                              (int)rates[i].time,
                              DoubleToString(rates[i].open,_Digits),
                              DoubleToString(rates[i].high,_Digits),
                              DoubleToString(rates[i].low,_Digits),
                              DoubleToString(rates[i].close,_Digits),
                              (int)rates[i].tick_volume);
      last_bar_time=rates[i].time;
     }
   g_last_bar_time=last_bar_time;

   double balance=AccountInfoDouble(ACCOUNT_BALANCE);
   double equity=AccountInfoDouble(ACCOUNT_EQUITY);
   double margin=AccountInfoDouble(ACCOUNT_MARGIN);
   double margin_free=AccountInfoDouble(ACCOUNT_MARGIN_FREE);
   string currency=AccountInfoString(ACCOUNT_CURRENCY);
   long leverage=AccountInfoInteger(ACCOUNT_LEVERAGE);
   double tick_value=SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_VALUE);
   double tick_size=SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_SIZE);
   double contract_size=SymbolInfoDouble(_Symbol,SYMBOL_TRADE_CONTRACT_SIZE);
   double lot_min=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MIN);
   double lot_step=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_STEP);
   double lot_max=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MAX);

   string positions_json="";
   bool first_pos=true;
   int total=PositionsTotal();
   for(int i=0;i<total;i++)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0)
         continue;
      if(!IsOurPosition())
         continue;
      long ptype=PositionGetInteger(POSITION_TYPE);
      string side=(ptype==POSITION_TYPE_BUY) ? "BUY" : "SELL";
      if(!first_pos) positions_json+=",";
      first_pos=false;
      positions_json+=StringFormat("{\"ticket\":%I64u,\"side\":\"%s\",\"volume\":%s,\"open\":%s,\"sl\":%s,\"tp\":%s,\"pnl\":%s}",
                                   ticket,side,
                                   DoubleToString(PositionGetDouble(POSITION_VOLUME),2),
                                   DoubleToString(PositionGetDouble(POSITION_PRICE_OPEN),_Digits),
                                   DoubleToString(PositionGetDouble(POSITION_SL),_Digits),
                                   DoubleToString(PositionGetDouble(POSITION_TP),_Digits),
                                   DoubleToString(PositionGetDouble(POSITION_PROFIT),_Digits));
     }
   if(g_paper.active)
     {
      if(!first_pos) positions_json+=",";
      positions_json+=StringFormat("{\"ticket\":0,\"side\":\"%s\",\"volume\":%s,\"open\":%s,\"sl\":%s,\"tp\":%s,\"pnl\":%s,\"paper\":true}",
                                   g_paper.side,
                                   DoubleToString(g_paper.lot,2),
                                   DoubleToString(g_paper.entry,_Digits),
                                   DoubleToString(g_paper.sl,_Digits),
                                   DoubleToString(g_paper.tp,_Digits),
                                   DoubleToString(PaperFloatingPnl(),_Digits));
     }
   int open_positions=CountOurPositions()+(g_paper.active?1:0);
   string mode=!g_auto ? "PAUSED" : (g_live ? "LIVE" : "PAPER");
   string snap=StringFormat(
                  "{\"symbol\":\"%s\",\"timeframe\":\"%s\",\"digits\":%d,\"point\":%s,"
                  "\"market\":{\"bid\":%s,\"ask\":%s,\"spread_points\":%s,\"point\":%s,\"digits\":%d},"
                  "\"bars\":[%s],"
                  "\"tick\":{\"time\":%d,\"bid\":%s,\"ask\":%s},"
                  "\"account\":{\"balance\":%s,\"equity\":%s,\"margin\":%s,\"margin_free\":%s,\"currency\":\"%s\","
                  "\"leverage\":%d,\"tick_value\":%s,\"tick_size\":%s,\"contract_size\":%s,"
                  "\"lot_min\":%s,\"lot_step\":%s,\"lot_max\":%s},"
                  "\"positions\":[%s],"
                  "\"risk\":{\"daily_loss_pct\":%s,\"spread_points\":%s,\"open_positions\":%d,\"trades_today\":%d},"
                  "\"mode\":\"%s\",\"request_cycle\":%s,\"bar_time\":%d,\"news\":\"%s\"}",
                  EscapeJson(_Symbol),TFName(),_Digits,DoubleToString(_Point,_Digits),
                  DoubleToString(bid,_Digits),DoubleToString(ask,_Digits),DoubleToString(SpreadPoints(),1),DoubleToString(_Point,_Digits),_Digits,
                  bars_json,
                  (int)TimeCurrent(),DoubleToString(bid,_Digits),DoubleToString(ask,_Digits),
                  DoubleToString(balance,2),DoubleToString(equity,2),DoubleToString(margin,2),DoubleToString(margin_free,2),EscapeJson(currency),
                  (int)leverage,DoubleToString(tick_value,6),DoubleToString(tick_size,6),DoubleToString(contract_size,2),
                  DoubleToString(lot_min,4),DoubleToString(lot_step,4),DoubleToString(lot_max,4),
                  positions_json,
                  DoubleToString(DailyLossPct(),3),DoubleToString(SpreadPoints(),1),open_positions,g_trades_today,
                  mode,request_cycle?"true":"false",(int)last_bar_time,EscapeJson(InpNewsNote));
   return snap;
  }

//+------------------------------------------------------------------+
bool SendContext(const bool request_cycle)
  {
   string snap=BuildSnapshotJson(request_cycle);
   string url=InpBridgeURL+"/api/v1/context";
   string resp="",headers="";
   int code=0;
   ResetLastError();
   bool ok=AGIHttpRequest("POST",url,snap,8000,resp,headers,code);
   if(!ok)
     {
      g_http_error=GetLastError();
      g_bridge_online=false;
      g_running=false;
      string msg="";
      if(g_http_error==4014)
         msg="Chưa cho phép WebRequest — thêm "+InpBridgeURL+" vào Tools > Options > Expert Advisors";
      else
         msg=StringFormat("Bridge không phản hồi (mã %d, lỗi %d)",code,g_http_error);
      if(g_status_msg!=msg)
        {
         PushLocalFeed("error",msg);
         g_status_msg=msg;
        }
      return false;
     }
   g_bridge_online=true;
   g_http_error=0;
   CAGIJson js;
   if(js.Parse(resp))
     {
      g_running=js.GetBool("running",true);
      if(g_running)
         g_status_msg="Đang chờ hội đồng phân tích...";
     }
   else
      g_running=true;
   return true;
  }

//+------------------------------------------------------------------+
void ProcessNewVerdict()
  {
   string action=g_verdict.action;
   string sum=g_verdict.summary;
   if(sum=="") sum=action;
   PushLocalFeed(g_verdict.veto ? "warn" : "info",sum);
   g_status_msg=sum;
   g_next_cycle_at=TimeLocal()+InpCycleSeconds;
   ExecuteDecision();
   DrawOverlays(true);
  }

//+------------------------------------------------------------------+
void PollBridge()
  {
   ENUM_TIMEFRAMES tf=ActiveTF();
   string url=StringFormat("%s/api/v1/poll?symbol=%s&tf=%s",InpBridgeURL,AGIUrlEncode(_Symbol),AGIUrlEncode(TFName()));
   string resp="",headers="";
   int code=0;
   ResetLastError();
   bool ok=AGIHttpRequest("GET",url,"",InpHttpTimeoutMs,resp,headers,code);
   if(!ok)
     {
      int err=GetLastError();
      g_bridge_online=false;
      g_fcc_healthy=false;
      g_running=false;
      if(g_http_error!=err || g_status_msg=="")
        {
         g_http_error=err;
         string msg="";
         if(err==4014)
            msg="WebRequest bị chặn (4014): thêm "+InpBridgeURL+" vào Tools > Options > Expert Advisors";
         else
            msg=StringFormat("Mất kết nối bridge (lỗi %d) — fallback WAIT",err);
         g_status_msg=msg;
         PushLocalFeed("error",msg);
        }
      return;
     }
   g_bridge_online=true;
   g_http_error=0;
   CAGIJson js;
   if(!js.Parse(resp))
     {
      g_status_msg="JSON bridge không hợp lệ";
      return;
     }
   g_running=js.GetBool("running",false);
   g_fcc_healthy=js.GetBool("fcc.healthy",false);
   string fm=js.GetString("fcc.model","");
   if(fm!="")
      g_fcc_model=fm;
   long seq=js.GetLong("seq",0);
   // feed
   int fc=js.GetArraySize("feed");
   g_feed_count=0;
   int start=fc-AGI_PANEL_FEED_MAX;
   if(start<0) start=0;
   for(int i=start;i<fc;i++)
     {
      if(g_feed_count>=AGI_PANEL_FEED_MAX)
         break;
      string base="feed."+IntegerToString(i)+".";
      g_feed[g_feed_count].time=js.GetString(base+"time","");
      g_feed[g_feed_count].level=js.GetString(base+"level","info");
      g_feed[g_feed_count].text=js.GetString(base+"text","");
      g_feed_count++;
     }
   // new decision
   if(g_first_poll)
     {
      // After attach/recompile: show the last known verdict but NEVER execute a stale signal.
      g_first_poll=false;
      g_last_seq=seq;
      if(js.Find("decision.action")>=0)
        {
         AGITradeVerdict v0;
         if(AGIParseVerdict(js,"decision.",v0))
           {
            g_verdict=v0;
            g_has_verdict=true;
            g_last_processed_id=v0.id;
            if(v0.model_used!="")
               g_fcc_model=v0.model_used;
            g_next_cycle_at=TimeLocal()+InpCycleSeconds;
            DrawOverlays(true);
           }
        }
      return;
     }
   if(seq!=g_last_seq && js.Find("decision.action")>=0)
     {
      AGITradeVerdict v;
      if(AGIParseVerdict(js,"decision.",v))
        {
         g_last_seq=seq;
         g_verdict=v;
         g_has_verdict=true;
         if(v.model_used!="")
            g_fcc_model=v.model_used;
         if(v.id!=g_last_processed_id)
           {
            g_last_processed_id=v.id;
            ProcessNewVerdict();
           }
        }
     }
   else if(seq==0)
     {
      g_last_seq=0;
     }
  }

//+------------------------------------------------------------------+
void OpenPaper(const string side,const double sl,const double tp,const double lot,const string id,const string regime)
  {
   double bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
   if(bid<=0 || ask<=0)
      return;
   g_paper.active=true;
   g_paper.side=side;
   g_paper.entry=(side=="BUY") ? ask : bid;
   g_paper.sl=sl;
   g_paper.tp=tp;
   g_paper.lot=lot;
   g_paper.open_time=TimeCurrent();
   g_paper.decision_id=id;
   g_paper.regime=regime;
   g_trades_today++;
   string msg=StringFormat("PAPER mở %s %s lot @ %s (SL %s, TP %s)",side,DoubleToString(lot,2),
                           DoubleToString(g_paper.entry,_Digits),DoubleToString(sl,_Digits),DoubleToString(tp,_Digits));
   PushLocalFeed("info",msg);
   PostEvent("info",msg);
   Print("[OnChartAGI] ",msg);
  }

//+------------------------------------------------------------------+
void ClosePaper(const string reason,const double price_override=0.0)
  {
   if(!g_paper.active)
      return;
   double bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
   double px=price_override;
   if(px<=0)
      px=(g_paper.side=="BUY") ? bid : ask;
   double dir=(g_paper.side=="BUY") ? 1.0 : -1.0;
   double pnl_money=(px-g_paper.entry)*dir*g_paper.lot*PriceValuePerUnit();
   double risk_money=MathAbs(g_paper.entry-g_paper.sl)*g_paper.lot*PriceValuePerUnit();
   double pnl_r=(risk_money>0) ? pnl_money/risk_money : 0.0;
   string outcome="BE";
   if(pnl_r>0.05) outcome="WIN";
   else if(pnl_r<-0.05) outcome="LOSS";
   string body=StringFormat(
                  "{\"decision_id\":\"%s\",\"symbol\":\"%s\",\"action\":\"%s\",\"side\":\"%s\",\"regime\":\"%s\","
                  "\"entry\":%s,\"exit\":%s,\"lot\":%s,\"pnl\":%s,\"pnl_r\":%s,\"outcome\":\"%s\",\"exit_reason\":\"%s\","
                  "\"note\":\"paper simulation\"}",
                  EscapeJson(g_paper.decision_id),EscapeJson(_Symbol),
                  g_paper.side,EscapeJson(g_paper.side),EscapeJson(g_paper.regime),
                  DoubleToString(g_paper.entry,_Digits),DoubleToString(px,_Digits),
                  DoubleToString(g_paper.lot,2),DoubleToString(pnl_money,2),DoubleToString(pnl_r,3),
                  outcome,EscapeJson(reason));
   string resp="",headers="";
   int code=0;
   AGIHttpRequest("POST",InpBridgeURL+"/api/v1/outcome",body,3000,resp,headers,code);
   string msg=StringFormat("PAPER đóng %s @ %s — %s (%s, %+.2fR)",g_paper.side,
                           DoubleToString(px,_Digits),outcome,reason,pnl_r);
   PushLocalFeed("outcome",msg);
   Print("[OnChartAGI] ",msg);
   g_paper.active=false;
   g_paper.side="";
   g_overlay_sig="";
   DrawOverlays(true);
  }

//+------------------------------------------------------------------+
void ManagePaperOnTick()
  {
   if(!g_paper.active)
      return;
   double bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
   if(bid<=0 || ask<=0)
      return;
   if(g_paper.side=="BUY")
     {
      if(g_paper.sl>0 && bid<=g_paper.sl)
        {
         ClosePaper("SL",g_paper.sl);
         return;
        }
      if(g_paper.tp>0 && bid>=g_paper.tp)
        {
         ClosePaper("TP",g_paper.tp);
         return;
        }
     }
   else
     {
      if(g_paper.sl>0 && ask>=g_paper.sl)
        {
         ClosePaper("SL",g_paper.sl);
         return;
        }
      if(g_paper.tp>0 && ask<=g_paper.tp)
        {
         ClosePaper("TP",g_paper.tp);
         return;
        }
     }
  }

//+------------------------------------------------------------------+
double NormalizeLot(double lot)
  {
   double vmin=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MIN);
   double vmax=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MAX);
   double vstep=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_STEP);
   if(vstep<=0) vstep=0.01;
   if(vmin<=0) vmin=vstep;
   if(vmax<=0) vmax=100.0;
   double v=MathFloor(lot/vstep+1e-9)*vstep;
   if(v<vmin) v=vmin;
   if(v>vmax) v=vmax;
   return NormalizeDouble(v,2);
  }

//+------------------------------------------------------------------+
void LiveExecute(const string action,const double lot,const double sl,const double tp)
  {
   if(!g_live)
      return;
   string reason="";
   if(!CanExecuteNow(reason))
     {
      string msg="LIVE bỏ qua lệnh: "+reason;
      PushLocalFeed("warn",msg);
      PostEvent("warn",msg);
      return;
     }
   double ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
   double bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   int digits=(int)SymbolInfoInteger(_Symbol,SYMBOL_DIGITS);
   long stops_level=SymbolInfoInteger(_Symbol,SYMBOL_TRADE_STOPS_LEVEL);
   double min_dist=(double)stops_level*_Point;
   double dsl=(action=="BUY") ? (ask-sl) : (sl-bid);
   double dtp=(action=="BUY") ? (tp-ask) : (bid-tp);
   if(action=="BUY" && (sl>=ask || tp<=ask || sl<=0 || tp<=0))
     {
      PushLocalFeed("error","LIVE hủy: SL/TP không hợp lệ so với giá hiện tại");
      PostEvent("error","LIVE hủy: SL/TP không hợp lệ");
      return;
     }
   if(action=="SELL" && (sl<=bid || tp>=bid || sl<=0 || tp<=0))
     {
      PushLocalFeed("error","LIVE hủy: SL/TP không hợp lệ so với giá hiện tại");
      PostEvent("error","LIVE hủy: SL/TP không hợp lệ");
      return;
     }
   if(min_dist>0 && (dsl<min_dist || dtp<min_dist))
     {
      string msg=StringFormat("LIVE hủy: khoảng cách SL/TP quá gần (stops level %d điểm)",(int)stops_level);
      PushLocalFeed("error",msg);
      PostEvent("error",msg);
      return;
     }
   double vol=NormalizeLot(lot);
   g_trade.SetExpertMagicNumber(InpMagic);
   g_trade.SetDeviationInPoints(50);
   g_trade.SetTypeFillingBySymbol(_Symbol);
   bool ok=false;
   if(action=="BUY")
      ok=g_trade.Buy(vol,_Symbol,0.0,NormalizeDouble(sl,digits),NormalizeDouble(tp,digits),"OnChartAGI");
   else
      ok=g_trade.Sell(vol,_Symbol,0.0,NormalizeDouble(sl,digits),NormalizeDouble(tp,digits),"OnChartAGI");
   uint rc=g_trade.ResultRetcode();
   string msg="";
   if(ok && (rc==TRADE_RETCODE_DONE || rc==TRADE_RETCODE_PLACED || rc==TRADE_RETCODE_DONE_PARTIAL))
     {
      g_trades_today++;
      msg=StringFormat("LIVE %s %s lot @ %s (SL %s, TP %s) — ticket %I64u",
                       action,DoubleToString(vol,2),DoubleToString(g_trade.ResultPrice(),digits),
                       DoubleToString(sl,digits),DoubleToString(tp,digits),g_trade.ResultOrder());
      PushLocalFeed("info",msg);
     }
   else
     {
      msg=StringFormat("LIVE %s THẤT BẠI: retcode %u (%s)",action,rc,g_trade.ResultRetcodeDescription());
      PushLocalFeed("error",msg);
     }
   PostEvent(ok ? "info" : "error",msg);
   Print("[OnChartAGI] ",msg);
  }

//+------------------------------------------------------------------+
void ExecuteDecision()
  {
   if(!g_has_verdict || !g_verdict.valid)
      return;
   string action=g_verdict.action;
   if(action=="WAIT" || action=="HOLD")
      return;
   if(action=="CLOSE")
     {
      if(g_paper.active)
         ClosePaper("SIGNAL_CLOSE");
      if(g_live)
         CloseAllOurLive("SIGNAL_CLOSE");
      DrawOverlays(true);
      return;
     }
   if(action!="BUY" && action!="SELL")
      return;
   if(g_verdict.veto || g_verdict.abstain || g_verdict.lot<=0 || g_verdict.sl<=0 || g_verdict.tp<=0)
      return;
   if(!g_auto)
     {
      PushLocalFeed("warn","Tín hiệu "+action+" bị bỏ qua vì AUTO đang TẮT (PAUSED)");
      PostEvent("warn","Tín hiệu "+action+" bị bỏ qua vì AUTO đang TẮT (PAUSED)");
      return;
     }
   string reason="";
   if(!CanExecuteNow(reason))
     {
      PushLocalFeed("warn","Không thực thi "+action+": "+reason);
      PostEvent("warn","Không thực thi "+action+": "+reason);
      return;
     }
   // opposite / same direction existing positions
   if(g_live)
     {
      bool same_side=false;
      bool opposite=false;
      int total=PositionsTotal();
      for(int i=0;i<total;i++)
        {
         ulong ticket=PositionGetTicket(i);
         if(ticket==0 || !IsOurPosition())
            continue;
         long ptype=PositionGetInteger(POSITION_TYPE);
         string side=(ptype==POSITION_TYPE_BUY) ? "BUY" : "SELL";
         if(side==action) same_side=true;
         else opposite=true;
        }
      if(opposite)
         CloseAllOurLive("OPPOSITE_SIGNAL");
      if(same_side)
        {
         PushLocalFeed("info","Đã có vị thế LIVE cùng chiều — bỏ qua tín hiệu mới");
         PostEvent("info","Đã có vị thế LIVE cùng chiều — bỏ qua tín hiệu mới");
         return;
        }
      LiveExecute(action,g_verdict.lot,g_verdict.sl,g_verdict.tp);
     }
   else
     {
      if(g_paper.active)
        {
         if(g_paper.side==action)
           {
            PushLocalFeed("info","Đã có vị thế PAPER cùng chiều — giữ nguyên");
            PostEvent("info","Đã có vị thế PAPER cùng chiều — giữ nguyên");
            return;
           }
         ClosePaper("OPPOSITE_SIGNAL");
        }
      OpenPaper(action,g_verdict.sl,g_verdict.tp,g_verdict.lot,g_verdict.id,g_verdict.regime);
     }
   DrawOverlays(true);
  }

//+------------------------------------------------------------------+
void CloseAllOurLive(const string reason)
  {
   int total=PositionsTotal();
   int closed=0;
   for(int i=total-1;i>=0;i--)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0 || !IsOurPosition())
         continue;
      g_trade.SetExpertMagicNumber(InpMagic);
      g_trade.SetDeviationInPoints(50);
      g_trade.SetTypeFillingBySymbol(_Symbol);
      bool ok=g_trade.PositionClose(ticket,50);
      if(!ok)
         ok=g_trade.PositionClose(ticket);
      if(ok)
         closed++;
     }
   string msg=StringFormat("LIVE đóng %d vị thế (%s)",closed,reason);
   PushLocalFeed("info",msg);
   PostEvent("info",msg);
   Print("[OnChartAGI] ",msg);
   DrawOverlays(true);
  }

//+------------------------------------------------------------------+
void CloseAllPositions()
  {
   if(g_paper.active)
      ClosePaper("CLOSE_ALL");
   CloseAllOurLive("CLOSE_ALL");
   g_next_cycle_at=TimeLocal()+InpCycleSeconds;
   DrawOverlays(true);
  }

//+------------------------------------------------------------------+
void TrackLiveClosed()
  {
   // Record outcome when our live positions disappear (closed by SL/TP/manual)
   string cur="";
   int total=PositionsTotal();
   for(int i=0;i<total;i++)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0 || !IsOurPosition())
         continue;
      cur+=IntegerToString((long)ticket)+",";
     }
   if(g_live_tickets_sig!="" && cur!=g_live_tickets_sig)
     {
      string old_t[];
      int n=StringSplit(g_live_tickets_sig,44,old_t);
      for(int i=0;i<n;i++)
        {
         if(old_t[i]=="")
            continue;
         long ticket=StringToInteger(old_t[i]);
         if(StringFind(cur,old_t[i]+",")>=0)
            continue;
         // closed: compute realized PnL from history deals of this position
         if(HistorySelectByPosition(ticket))
           {
            int deals=HistoryDealsTotal();
            double net=0.0;
            string side="";
            double vol=0.0;
            long pos_id=ticket;
            for(int d=0;d<deals;d++)
              {
               ulong dticket=HistoryDealGetTicket(d);
               if(dticket==0)
                  continue;
               net+=HistoryDealGetDouble(dticket,DEAL_PROFIT)+HistoryDealGetDouble(dticket,DEAL_SWAP)+HistoryDealGetDouble(dticket,DEAL_COMMISSION);
               long entry=HistoryDealGetInteger(dticket,DEAL_ENTRY);
               if(entry==DEAL_ENTRY_IN)
                 {
                  long dtype=HistoryDealGetInteger(dticket,DEAL_TYPE);
                  side=(dtype==DEAL_TYPE_BUY) ? "BUY" : "SELL";
                  vol=HistoryDealGetDouble(dticket,DEAL_VOLUME);
                 }
              }
            string outcome=(net>0) ? "WIN" : (net<0 ? "LOSS" : "BE");
            string body=StringFormat(
                           "{\"symbol\":\"%s\",\"action\":\"%s\",\"side\":\"%s\",\"regime\":\"UNTAGGED\","
                           "\"lot\":%s,\"pnl\":%s,\"pnl_r\":%s,\"outcome\":\"%s\",\"exit_reason\":\"LIVE_CLOSED\","
                           "\"note\":\"live position %I64d closed\"}",
                           EscapeJson(_Symbol),side,side,DoubleToString(vol,2),
                           DoubleToString(net,2),DoubleToString(vol>0 ? net/(vol*PriceValuePerUnit()*10.0) : 0.0,3),
                           outcome,pos_id);
            string resp="",headers="";
            int code=0;
            AGIHttpRequest("POST",InpBridgeURL+"/api/v1/outcome",body,3000,resp,headers,code);
            string msg=StringFormat("LIVE đóng vị thế #%I64d — %s (%+.2f)",pos_id,outcome,net);
            PushLocalFeed("outcome",msg);
           }
        }
     }
   g_live_tickets_sig=cur;
  }

//+------------------------------------------------------------------+
void HandleButton(const string short_name)
  {
   datetime now=TimeLocal();
   bool was_confirm=(g_confirm_btn==short_name && now<=g_confirm_until);

   if(short_name==AGI_BTN_TOGGLE)
     {
      g_collapsed=!g_collapsed;
      g_confirm_btn="";
     }
   else if(short_name==AGI_BTN_AUTO)
     {
      g_auto=!g_auto;
      g_confirm_btn="";
      if(g_auto)
        {
         g_next_cycle_at=now;
         PushLocalFeed("info","AUTO đã BẬT — chế độ "+(g_live?"LIVE":"PAPER"));
         PostEvent("info","AUTO BẬT ("+(g_live?"LIVE":"PAPER")+")");
        }
      else
        {
         PushLocalFeed("warn","AUTO đã TẮT — PAUSED (không tự vào lệnh)");
         PostEvent("warn","AUTO TẮT — PAUSED");
        }
     }
   else if(short_name==AGI_BTN_CYCLE)
     {
      g_confirm_btn="";
      if(g_running)
        {
         PushLocalFeed("info","Hội đồng đang phân tích — vui lòng chờ");
        }
      else
        {
         if(SendContext(true))
           {
            PushLocalFeed("info","Đã gửi yêu cầu CHẠY COUNCIL NGAY");
            PostEvent("info","Chạy council thủ công");
           }
        }
     }
   else if(short_name==AGI_BTN_CLOSEALL)
     {
      if(was_confirm)
        {
         g_confirm_btn="";
         g_confirm_until=0;
         CloseAllPositions();
         PostEvent("warn","Người dùng xác nhận ĐÓNG TẤT CẢ");
        }
      else
        {
         g_confirm_btn=short_name;
         g_confirm_until=now+6;
        }
     }
   else if(short_name==AGI_BTN_MODE)
     {
      if(g_live)
        {
         // LIVE -> PAPER requires a single click (safe direction)
         g_live=false;
         g_confirm_btn="";
         g_confirm_until=0;
         PushLocalFeed("info","Đã chuyển về chế độ PAPER (mô phỏng)");
         PostEvent("info","Chuyển sang PAPER");
        }
      else if(was_confirm)
        {
         // second explicit click = LIVE confirmed
         g_live=true;
         g_confirm_btn="";
         g_confirm_until=0;
         PushLocalFeed("warn","⚠ LIVE ĐÃ BẬT — lệnh thật sẽ được gửi khi hội đồng đồng thuận");
         PostEvent("warn","⚠ Chuyển sang chế độ LIVE (xác nhận kép)");
        }
      else
        {
         g_confirm_btn=short_name;
         g_confirm_until=now+6;
         PushLocalFeed("warn","Nhấn CHẮC CHẮN? lần nữa trong 6s để bật LIVE");
         PostEvent("warn","Yêu cầu bật LIVE — chờ nhấn xác nhận lần 2 trong 6s");
        }
     }
   if(g_confirm_btn!="" && now>g_confirm_until)
      g_confirm_btn="";
   RefreshState();
   DrawOverlays();
   g_panel.Render(g_state,(int)ChartGetInteger(0,CHART_WIDTH_IN_PIXELS),(int)ChartGetInteger(0,CHART_HEIGHT_IN_PIXELS));
  }

//+------------------------------------------------------------------+
void OnChartEvent(const int id,const long &lparam,const double &dparam,const string &sparam)
  {
   if(id==CHARTEVENT_OBJECT_CLICK)
     {
      if(StringFind(sparam,AGI_OBJ_PREFIX)==0)
        {
         string short_name=StringSubstr(sparam,StringLen(AGI_OBJ_PREFIX));
         ObjectSetInteger(0,sparam,OBJPROP_STATE,false);
         HandleButton(short_name);
         ChartRedraw(0);
        }
     }
   else if(id==CHARTEVENT_CHART_CHANGE)
     {
      RefreshState();
      g_panel.Render(g_state,(int)ChartGetInteger(0,CHART_WIDTH_IN_PIXELS),(int)ChartGetInteger(0,CHART_HEIGHT_IN_PIXELS));
     }
  }

//+------------------------------------------------------------------+
void OnTimer()
  {
   datetime now=TimeLocal();
   UpdateDailyState();
   // poll bridge each second
   PollBridge();
   // sample equity every 2 seconds
   if(g_last_eq_sample_at==0 || now-g_last_eq_sample_at>=2)
     {
      g_last_eq_sample_at=now;
      SampleEquity();
     }
   // expire confirm
   if(g_confirm_btn!="" && now>g_confirm_until)
     {
      g_confirm_btn="";
      g_confirm_until=0;
     }
   // closed bar trigger
   ENUM_TIMEFRAMES tf=ActiveTF();
   datetime last_closed=iTime(_Symbol,tf,1);
   if(last_closed>0 && g_last_bar_time!=last_closed)
     {
      bool is_first=(g_last_bar_time==0);
      g_last_bar_time=last_closed;
      if(!is_first && g_auto && InpTriggerOnNewBar && !g_running)
        {
         if(SendContext(true))
            PushLocalFeed("info","Nến đóng mới — kích hoạt hội đồng");
         g_next_cycle_at=now+InpCycleSeconds;
        }
     }
   if(g_last_bar_time==0)
     {
      // ensure baseline is set without triggering on first attach
      g_last_bar_time=last_closed;
     }
   // timer cycle trigger
   if(g_auto && !g_running && now>=g_next_cycle_at)
     {
      if(SendContext(true))
         g_next_cycle_at=now+InpCycleSeconds; // verdict arrival resets exact countdown
      else
         g_next_cycle_at=now+5; // retry quickly if bridge offline
     }
   if(!g_auto)
      g_running=false;

   RefreshState();
   if(g_has_verdict)
     {
      // update overlays when decision/paper state changed
      DrawOverlays(false);
     }
   g_panel.Render(g_state,(int)ChartGetInteger(0,CHART_WIDTH_IN_PIXELS),(int)ChartGetInteger(0,CHART_HEIGHT_IN_PIXELS));
   g_last_render_at=now;
  }

//+------------------------------------------------------------------+
void OnTick()
  {
   ManagePaperOnTick();
   if(g_live)
      TrackLiveClosed();
  }

//+------------------------------------------------------------------+
void RefreshState()
  {
   g_state.symbol=_Symbol;
   g_state.tf_label=TFName();
   g_state.auto_enabled=g_auto;
   g_state.live_mode=g_live;
   g_state.collapsed=g_collapsed;
   if(!g_auto)
      g_state.mode_label="PAUSED";
   else
      g_state.mode_label=g_live ? "AUTO · LIVE" : "AUTO · PAPER";
   g_state.bridge_online=g_bridge_online;
   g_state.fcc_healthy=g_fcc_healthy;
   g_state.running=g_running;
   g_state.fcc_model=g_fcc_model;
   g_state.status_msg=g_status_msg;
   g_state.paper_note=g_paper.active ? ("PAPER: "+g_paper.side+" "+DoubleToString(g_paper.lot,2)+" @ "+DoubleToString(g_paper.entry,_Digits)) : "";
   g_state.balance=AccountInfoDouble(ACCOUNT_BALANCE);
   g_state.equity=AccountInfoDouble(ACCOUNT_EQUITY);
   g_state.floating_pnl=OurFloatingPnl()+PaperFloatingPnl();
   g_state.daily_loss_pct=DailyLossPct();
   g_state.daily_loss_limit=InpDailyLossStopPct;
   g_state.risk_budget_used_pct=(InpDailyLossStopPct>0) ? g_state.daily_loss_pct/InpDailyLossStopPct*100.0 : 0.0;
   g_state.has_verdict=g_has_verdict;
   if(g_has_verdict)
      g_state.verdict=g_verdict;
   else
      g_state.verdict.Reset();
   g_state.feed_count=g_feed_count;
   for(int i=0;i<AGI_PANEL_FEED_MAX;i++)
      g_state.feed[i]=g_feed[i];
   g_state.eq_count=g_eq_count;
   for(int i=0;i<g_eq_count;i++)
      g_state.eq_curve[i]=g_eq[i];
   datetime now=TimeLocal();
   int cd=(int)(g_next_cycle_at-now);
   if(cd<0) cd=0;
   if(cd>InpCycleSeconds) cd=InpCycleSeconds;
   g_state.countdown_sec=g_auto ? cd : 0;
   g_state.confirm_btn=g_confirm_btn;
   g_state.price_bid=SymbolInfoDouble(_Symbol,SYMBOL_BID);
   g_state.price_ask=SymbolInfoDouble(_Symbol,SYMBOL_ASK);
  }

//+------------------------------------------------------------------+
//| Overlays: entry/SL/TP lines, zones, arrow, position markers       |
//+------------------------------------------------------------------+
void DeleteOverlayObjects()
  {
   string ov_prefix=AGI_OBJ_PREFIX+"ov_";
   int total=ObjectsTotal(0,-1,-1);
   for(int i=total-1;i>=0;i--)
     {
      string name=ObjectName(0,i,-1);
      if(StringFind(name,ov_prefix)==0)
         ObjectDelete(0,name);
     }
  }

//+------------------------------------------------------------------+
void MakeHLine(const string name,const double price,const color clr,const ENUM_LINE_STYLE style,const int width)
  {
   if(ObjectFind(0,name)<0)
     {
      if(!ObjectCreate(0,name,OBJ_HLINE,0,0,price))
         return;
      ObjectSetInteger(0,name,OBJPROP_SELECTABLE,false);
      ObjectSetInteger(0,name,OBJPROP_HIDDEN,true);
      ObjectSetInteger(0,name,OBJPROP_BACK,false);
      ObjectSetInteger(0,name,OBJPROP_TIMEFRAMES,OBJ_ALL_PERIODS);
     }
   ObjectSetDouble(0,name,OBJPROP_PRICE,price);
   ObjectSetInteger(0,name,OBJPROP_COLOR,clr);
   ObjectSetInteger(0,name,OBJPROP_STYLE,style);
   ObjectSetInteger(0,name,OBJPROP_WIDTH,width);
  }

//+------------------------------------------------------------------+
void MakeLabel(const string name,const datetime t,const double price,const string text,const color clr,const int fsize=8)
  {
   if(ObjectFind(0,name)<0)
     {
      if(!ObjectCreate(0,name,OBJ_TEXT,0,t,price))
         return;
      ObjectSetInteger(0,name,OBJPROP_SELECTABLE,false);
      ObjectSetInteger(0,name,OBJPROP_HIDDEN,true);
      ObjectSetInteger(0,name,OBJPROP_BACK,false);
      ObjectSetInteger(0,name,OBJPROP_TIMEFRAMES,OBJ_ALL_PERIODS);
      ObjectSetString(0,name,OBJPROP_FONT,InpFont);
     }
   ObjectSetInteger(0,name,OBJPROP_TIME,t);
   ObjectSetDouble(0,name,OBJPROP_PRICE,price);
   ObjectSetString(0,name,OBJPROP_TEXT,text);
   ObjectSetInteger(0,name,OBJPROP_COLOR,clr);
   ObjectSetInteger(0,name,OBJPROP_FONTSIZE,fsize);
   ObjectSetInteger(0,name,OBJPROP_ANCHOR,ANCHOR_LEFT);
  }

//+------------------------------------------------------------------+
void MakeZone(const string name,const datetime t1,const datetime t2,const double p1,const double p2,const color clr)
  {
   if(ObjectFind(0,name)<0)
     {
      if(!ObjectCreate(0,name,OBJ_RECTANGLE,0,t1,p1,t2,p2))
         return;
      ObjectSetInteger(0,name,OBJPROP_SELECTABLE,false);
      ObjectSetInteger(0,name,OBJPROP_HIDDEN,true);
      ObjectSetInteger(0,name,OBJPROP_BACK,true);
      ObjectSetInteger(0,name,OBJPROP_FILL,false);
      ObjectSetInteger(0,name,OBJPROP_WIDTH,1);
      ObjectSetInteger(0,name,OBJPROP_STYLE,STYLE_DOT);
      ObjectSetInteger(0,name,OBJPROP_TIMEFRAMES,OBJ_ALL_PERIODS);
     }
   ObjectSetInteger(0,name,OBJPROP_TIME,0,t1);
   ObjectSetInteger(0,name,OBJPROP_TIME,1,t2);
   ObjectSetDouble(0,name,OBJPROP_PRICE,0,p1);
   ObjectSetDouble(0,name,OBJPROP_PRICE,1,p2);
   ObjectSetInteger(0,name,OBJPROP_COLOR,clr);
   ObjectSetInteger(0,name,OBJPROP_FILL,false);
  }

//+------------------------------------------------------------------+
void MakeArrow(const string name,const datetime t,const double price,const bool up,const color clr)
  {
   if(ObjectFind(0,name)<0)
     {
      if(!ObjectCreate(0,name,OBJ_ARROW,0,t,price))
         return;
      ObjectSetInteger(0,name,OBJPROP_SELECTABLE,false);
      ObjectSetInteger(0,name,OBJPROP_HIDDEN,true);
      ObjectSetInteger(0,name,OBJPROP_BACK,false);
      ObjectSetInteger(0,name,OBJPROP_TIMEFRAMES,OBJ_ALL_PERIODS);
      ObjectSetInteger(0,name,OBJPROP_WIDTH,2);
     }
   ObjectSetInteger(0,name,OBJPROP_TIME,t);
   ObjectSetDouble(0,name,OBJPROP_PRICE,price);
   ObjectSetInteger(0,name,OBJPROP_ARROWCODE,up ? 233 : 234);
   ObjectSetInteger(0,name,OBJPROP_COLOR,clr);
   ObjectSetInteger(0,name,OBJPROP_WIDTH,2);
  }

//+------------------------------------------------------------------+
void DrawOverlays(const bool force=false)
  {
   // build signature to avoid needless redraws
   string sig=(g_has_verdict ? g_verdict.id+","+g_verdict.action : "none");
   sig+=g_auto ? ",auto" : ",paused";
   sig+=","+(g_live ? "live" : "paper");
   sig+=g_paper.active ? (",pp_"+g_paper.side) : ",pp_none";
   int total=PositionsTotal();
   for(int i=0;i<total;i++)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0)
         continue;
      if(IsOurPosition())
         sig+=StringFormat(",pos%I64u",ticket);
     }
   if(!force && sig==g_overlay_sig)
      return;
   g_overlay_sig=sig;
   DeleteOverlayObjects();
   ENUM_TIMEFRAMES tf=ActiveTF();
   datetime t0=iTime(_Symbol,tf,0);
   if(t0<=0)
      return;
   int psec=PeriodSeconds(tf);
   if(psec<=0) psec=300;
   datetime t_anchor=iTime(_Symbol,tf,1);
   if(t_anchor<=0) t_anchor=t0;
   datetime t_end=t0+psec*10;
   int digits=_Digits;
   color clr_bull=clrLimeGreen;
   color clr_bear=clrTomato;
   color clr_sl=clrTomato;
   color clr_tp=clrLimeGreen;
   color clr_entry=clrDeepSkyBlue;
   string pfx=AGI_OBJ_PREFIX+"ov_";

   // --- proposed levels from latest verdict ---
   if(g_has_verdict && !g_verdict.veto && (g_verdict.action=="BUY" || g_verdict.action=="SELL"))
     {
      bool is_buy=(g_verdict.action=="BUY");
      color dir_clr=is_buy ? clr_bull : clr_bear;
      double entry=g_verdict.entry;
      double sl=g_verdict.sl;
      double tp=g_verdict.tp;
      if(entry>0)
        {
         MakeHLine(pfx+"entry",entry,clr_entry,STYLE_DASH,2);
         MakeLabel(pfx+"lbl_entry",t_anchor,entry,StringFormat("  ENTRY %s %s",g_verdict.action,DoubleToString(entry,digits)),clr_entry,8);
         MakeArrow(pfx+"arrow",t_anchor,entry,is_buy,dir_clr);
        }
      if(sl>0)
        {
         MakeHLine(pfx+"sl",sl,clr_sl,STYLE_DOT,2);
         double d_sl=MathAbs(entry-sl);
         MakeLabel(pfx+"lbl_sl",t_anchor,sl,StringFormat("  SL %s  (-%s / %.0f pts)",DoubleToString(sl,digits),
                                                          DoubleToString(d_sl,digits),d_sl/_Point),clr_sl,8);
        }
      if(tp>0)
        {
         MakeHLine(pfx+"tp",tp,clr_tp,STYLE_DOT,2);
         double d_tp=MathAbs(tp-entry);
         MakeLabel(pfx+"lbl_tp",t_anchor,tp,StringFormat("  TP %s  (+%s / %.0f pts)",DoubleToString(tp,digits),
                                                          DoubleToString(d_tp,digits),d_tp/_Point),clr_tp,8);
        }
      if(entry>0 && tp>0)
         MakeZone(pfx+"zone_tp",t_anchor,t_end,entry,tp,clrLimeGreen);
      if(entry>0 && sl>0)
         MakeZone(pfx+"zone_sl",t_anchor,t_end,entry,sl,clrTomato);
     }

   // --- live position markers ---
   for(int i=0;i<total;i++)
     {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0 || !IsOurPosition())
         continue;
      long ptype=PositionGetInteger(POSITION_TYPE);
      bool is_buy=(ptype==POSITION_TYPE_BUY);
      double open=PositionGetDouble(POSITION_PRICE_OPEN);
      double psl=PositionGetDouble(POSITION_SL);
      double ptp=PositionGetDouble(POSITION_TP);
      double pnl=PositionGetDouble(POSITION_PROFIT);
      double vol=PositionGetDouble(POSITION_VOLUME);
      datetime t_open=(datetime)PositionGetInteger(POSITION_TIME);
      string tag=StringFormat("pos_%I64u",ticket);
      color c=is_buy ? clr_bull : clr_bear;
      MakeHLine(pfx+tag+"_open",open,c,STYLE_SOLID,1);
      MakeArrow(pfx+tag+"_arrow",t_open,open,is_buy,c);
      MakeLabel(pfx+tag+"_lbl",t_open,open,StringFormat("  LIVE #%I64u %s %s @ %s · PnL %+.2f",
                                                         ticket,is_buy?"BUY":"SELL",DoubleToString(vol,2),
                                                         DoubleToString(open,digits),pnl),c,8);
      if(psl>0)
         MakeHLine(pfx+tag+"_sl",psl,clr_sl,STYLE_DOT,1);
      if(ptp>0)
         MakeHLine(pfx+tag+"_tp",ptp,clr_tp,STYLE_DOT,1);
     }

   // --- paper position marker ---
   if(g_paper.active)
     {
      bool is_buy=(g_paper.side=="BUY");
      color c=is_buy ? clr_bull : clr_bear;
      MakeHLine(pfx+"paper_open",g_paper.entry,c,STYLE_SOLID,2);
      MakeArrow(pfx+"paper_arrow",g_paper.open_time,g_paper.entry,is_buy,c);
      MakeLabel(pfx+"paper_lbl",g_paper.open_time,g_paper.entry,
                StringFormat("  PAPER %s %s @ %s · PnL %+.2f",g_paper.side,DoubleToString(g_paper.lot,2),
                             DoubleToString(g_paper.entry,digits),PaperFloatingPnl()),c,8);
      if(g_paper.sl>0)
         MakeHLine(pfx+"paper_sl",g_paper.sl,clr_sl,STYLE_DOT,2);
      if(g_paper.tp>0)
         MakeHLine(pfx+"paper_tp",g_paper.tp,clr_tp,STYLE_DOT,2);
     }
   ChartRedraw(0);
  }
//+------------------------------------------------------------------+
