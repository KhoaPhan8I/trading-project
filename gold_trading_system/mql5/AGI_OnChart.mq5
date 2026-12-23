//+------------------------------------------------------------------+
//|                                                  AGI_OnChart.mq5 |
//|  100% ON-CHART AGI trading HUD (no website dashboard needed).    |
//|  Reads `onchart_state` v1 from the localhost companion bridge    |
//|  (http://127.0.0.1:8787/state) or MQL5\Files fallback, renders   |
//|  CCanvas HUD/panel, OBJ_* trade overlays and OBJ_BUTTON controls |
//|  driven by ChartEvent.                                           |
//|                                                                  |
//|  SAFETY: PAPER only by default. LIVE requires two in-chart       |
//|  confirmations + bridge confirm token; this EA never places real |
//|  orders and has no trade functions (no OrderSend).               |
//+------------------------------------------------------------------+
#property copyright "AGI On-Chart · gold_trading_system"
#property link      "http://127.0.0.1:8787"
#property version   "1.00"
#property description "On-chart AGI council HUD + controls (reads local bridge :8787 or file IPC). PAPER only, no OrderSend."

#include <Canvas/Canvas.mqh>

//--- inputs -----------------------------------------------------------
input string InpBridgeUrl       = "http://127.0.0.1:8787";  // Bridge URL (add to WebRequest whitelist)
input bool   InpUseWebRequest   = true;                      // Use HTTP GET/POST to bridge
input bool   InpUseFileFallback = true;                      // Fallback: read/write MQL5\Files
input string InpStateFile       = "agi_onchart_state.json";  // Fallback state file in MQL5\Files
input string InpCmdFile         = "agi_onchart_cmd.json";     // Fallback command file in MQL5\Files
input int    InpPollSeconds     = 1;                         // State polling period (seconds)
input int    InpTimeoutMs       = 1500;                      // WebRequest timeout (milliseconds)
input bool   InpHideOHLC        = true;                      // Hide native OHLC text (restored on remove)
input int    InpHudY            = 20;                        // HUD top offset below native symbol header (px)
input int    InpPanelX          = 12;                        // Panel X offset (pixels)
input int    InpPanelY          = 56;                        // Panel Y offset (pixels)
input int    InpCanvasWidth     = 450;                       // Panel width (pixels)
input int    InpThemeMode       = 0;                         // Theme: 0=auto,1=dark,2=light
input bool   InpStartCollapsed  = false;                     // Start with panel collapsed
input bool   InpShowTradeLines  = true;                      // Draw SL/TP/entry overlays on chart
input int    InpFontSize        = 12;                        // Base font size (HUD/labels px)

//--- theme + palette --------------------------------------------------
color C_BG, C_PANEL, C_PANEL2, C_BORDER, C_TEXT, C_DIM, C_GRID;
color C_GREEN, C_RED, C_AMBER, C_BLUE, C_PURPLE, C_BTN;
color C_ZONE_TP, C_ZONE_SL, C_ACCENT;

CCanvas g_hud, g_panel, g_dlg;
bool  g_hud_on    = false;
int   g_hud_w = 0, g_hud_h = 0, g_hud_x = -9999, g_hud_y = -9999;
bool  g_panel_on  = false;
int   g_panel_w = 0, g_panel_h = 0, g_panel_x = -9999, g_panel_y = -9999;
bool  g_dlg_on    = false;
int   g_dlg_w = 0, g_dlg_h = 0, g_dlg_x = -9999, g_dlg_y = -9999;

int g_layout_panel_x = 12, g_layout_panel_y = 44, g_layout_panel_w = 450, g_layout_panel_h = 440;

//--- runtime flags ----------------------------------------------------
bool   g_connected = false;
bool   g_collapsed = false;
int    g_dlg_kind = 0;       // 0 none, 1 close all, 2 live step 1, 3 live step 2
bool   g_need_redraw = true;
uint   g_last_poll_ms = 0;
uint   g_next_poll_ms = 0;
uint   g_poll_delay_ms = 1000;
long   g_prev_show_ohlc = 1;
bool   g_warned_net = false;
string g_parse_error = "";

//--- data structures --------------------------------------------------
struct SRoleView
{
   string role;
   string stance;
   double confidence;
   string summary;
};

struct SPosView
{
   long   ticket;
   string symbol;
   string side;
   double lot;
   double entry;
   double sl;
   double tp;
   double pnl;
   double opened_ts;
};

struct SEvtView
{
   string level;
   string msg;
   double ts_epoch;
};

struct SState
{
   bool   valid;
   long   seq;
   string mode;
   bool   auto_on;
   bool   paused;
   string agi_mode;
   string symbol;
   string timeframe;
   string fcc_status;
   string fcc_model;
   double fcc_latency;
   string fcc_error;
   double equity, balance, floating_pnl, daily_pnl, daily_pnl_pct, daily_risk_used, daily_loss_limit;
   string currency;
   string regime;
   int    votes_bull, votes_bear, votes_neutral;
   double confidence, uncertainty;
   string council_action;
   string rationale;
   string memory_note;
   string lessons_used;
   string proposed_action, action;
   double entry, sl, tp, lot, risk_pct, risk_amount, rr, sl_dist, tp_dist;
   bool   veto;
   string veto_reasons;
   bool   advisory_only, executed;
   long   ticket;
   double cycle_interval, next_cycle_ts, last_cycle_ts;
   int    cycle_count;
   string last_trigger;
   bool   kill_switch, paper_only, live_armed, live_exec_enabled;
   double max_risk_pct, max_daily_loss_pct, max_spread, min_confidence, max_uncertainty;
   int    max_positions;
   string generated_at;
};

SState     g_st;
SRoleView  g_roles[];
SPosView   g_positions[];
SEvtView   g_events[];
double     g_curve[];

//+------------------------------------------------------------------+
//| Minimal JSON parser (UTF-8 strings are converted to UTF-16 by     |
//| CharArrayToString(..., CP_UTF8) before parsing).                  |
//+------------------------------------------------------------------+
class JVal
{
public:
   int      type;   // 0 null, 1 bool, 2 number, 3 string, 4 array, 5 object
   bool     bv;
   double   nv;
   string   sv;
   string   keys[];
   JVal    *items[];
   int      cnt;

   JVal() { type = 0; bv = false; nv = 0.0; sv = ""; cnt = 0; }

   ~JVal()
   {
      for(int i = 0; i < cnt; i++)
      {
         if(CheckPointer(items[i]) == POINTER_DYNAMIC)
            delete items[i];
      }
   }

   void AddItem(const string key, JVal *v)
   {
      int n = cnt;
      cnt = n + 1;
      ArrayResize(keys, n + 1);
      ArrayResize(items, n + 1);
      keys[n] = key;
      items[n] = v;
   }

   JVal* Get(const string key)
   {
      for(int i = 0; i < cnt; i++)
         if(keys[i] == key) return items[i];
      return NULL;
   }

   JVal* At(const int idx)
   {
      if(idx >= 0 && idx < cnt) return items[idx];
      return NULL;
   }
};

int JP_SkipWs(const string s, int p)
{
   int L = StringLen(s);
   while(p < L)
   {
      ushort c = StringGetCharacter(s, p);
      if(c == 32 || c == 9 || c == 10 || c == 13) p++;
      else break;
   }
   return p;
}

ushort JP_Hex4(const string s, int p)
{
   ushort v = 0;
   int L = StringLen(s);
   for(int i = 0; i < 4 && p + i < L; i++)
   {
      ushort c = StringGetCharacter(s, p + i);
      ushort d = 0;
      if(c >= 48 && c <= 57) d = (ushort)(c - 48);
      else if(c >= 97 && c <= 102) d = (ushort)(c - 97 + 10);
      else if(c >= 65 && c <= 70) d = (ushort)(c - 65 + 10);
      v = (ushort)(v * 16 + d);
   }
   return v;
}

string JP_ParseString(const string s, int &p)
{
   string out = "";
   int L = StringLen(s);
   if(p >= L || StringGetCharacter(s, p) != 34) return out;
   p++; // skip opening quote
   while(p < L)
   {
      ushort c = StringGetCharacter(s, p);
      if(c == 34) { p++; break; }
      if(c == 92) // backslash escape
      {
         p++;
         if(p >= L) break;
         ushort e = StringGetCharacter(s, p);
         if(e == 110)      { out += ShortToString(10); p++; }
         else if(e == 116) { out += ShortToString(9);  p++; }
         else if(e == 114) { out += ShortToString(13); p++; }
         else if(e == 98)  { out += ShortToString(8);  p++; }
         else if(e == 102) { out += ShortToString(12); p++; }
         else if(e == 117)
         {
            ushort code = JP_Hex4(s, p + 1);
            out += ShortToString(code);
            p += 5; // 'u' + 4 hex digits
         }
         else { out += ShortToString(e); p++; }
         continue;
      }
      out += ShortToString(c);
      p++;
   }
   return out;
}

JVal* JP_ParseValue(const string s, int &p);

JVal* JP_ParseArray(const string s, int &p)
{
   JVal *arr = new JVal();
   arr.type = 4;
   p++; // [
   int L = StringLen(s);
   p = JP_SkipWs(s, p);
   if(p < L && StringGetCharacter(s, p) == 93) { p++; return arr; }
   while(p < L)
   {
      p = JP_SkipWs(s, p);
      JVal *v = JP_ParseValue(s, p);
      arr.AddItem("", v);
      p = JP_SkipWs(s, p);
      if(p >= L) break;
      ushort c = StringGetCharacter(s, p);
      if(c == 44) { p++; continue; }
      if(c == 93) { p++; break; }
      break;
   }
   return arr;
}

JVal* JP_ParseObject(const string s, int &p)
{
   JVal *obj = new JVal();
   obj.type = 5;
   p++; // {
   int L = StringLen(s);
   p = JP_SkipWs(s, p);
   if(p < L && StringGetCharacter(s, p) == 125) { p++; return obj; }
   while(p < L)
   {
      p = JP_SkipWs(s, p);
      if(p >= L || StringGetCharacter(s, p) != 34) break;
      string key = JP_ParseString(s, p);
      p = JP_SkipWs(s, p);
      if(p < L && StringGetCharacter(s, p) == 58) p++; // :
      p = JP_SkipWs(s, p);
      JVal *v = JP_ParseValue(s, p);
      obj.AddItem(key, v);
      p = JP_SkipWs(s, p);
      if(p >= L) break;
      ushort c = StringGetCharacter(s, p);
      if(c == 44) { p++; continue; }
      if(c == 125) { p++; break; }
      break;
   }
   return obj;
}

JVal* JP_ParseValue(const string s, int &p)
{
   int L = StringLen(s);
   p = JP_SkipWs(s, p);
   JVal *v = new JVal();
   if(p >= L) return v;
   ushort c = StringGetCharacter(s, p);
   if(c == 123) { delete v; return JP_ParseObject(s, p); }
   if(c == 91)  { delete v; return JP_ParseArray(s, p); }
   if(c == 34)  { v.type = 3; v.sv = JP_ParseString(s, p); return v; }
   if(c == 116) // true
   {
      if(StringSubstr(s, p, 4) == "true") { v.type = 1; v.bv = true; p += 4; return v; }
   }
   if(c == 102) // false
   {
      if(StringSubstr(s, p, 5) == "false") { v.type = 1; v.bv = false; p += 5; return v; }
   }
   if(c == 110) // null
   {
      if(StringSubstr(s, p, 4) == "null") { v.type = 0; p += 4; return v; }
   }
   int start = p;
   while(p < L)
   {
      ushort d = StringGetCharacter(s, p);
      if((d >= 48 && d <= 57) || d == 45 || d == 43 || d == 46 || d == 101 || d == 69) p++;
      else break;
   }
   string num = StringSubstr(s, start, p - start);
   v.type = 2;
   v.nv = StringToDouble(num);
   return v;
}

JVal* JGet(JVal *o, const string key)
{
   if(o == NULL || o.type != 5) return NULL;
   return o.Get(key);
}

string JStr(JVal *o, const string key, const string def = "")
{
   JVal *v = JGet(o, key);
   if(v == NULL || v.type != 3) return def;
   return v.sv;
}

double JNum(JVal *o, const string key, const double def = 0.0)
{
   JVal *v = JGet(o, key);
   if(v == NULL) return def;
   if(v.type == 2) return v.nv;
   if(v.type == 3) return StringToDouble(v.sv);
   return def;
}

long JInt(JVal *o, const string key, const long def = 0)
{
   JVal *v = JGet(o, key);
   if(v == NULL) return def;
   if(v.type == 2) return (long)MathRound(v.nv);
   if(v.type == 3) return (long)StringToInteger(v.sv);
   return def;
}

bool JBool(JVal *o, const string key, const bool def = false)
{
   JVal *v = JGet(o, key);
   if(v == NULL) return def;
   if(v.type == 1) return v.bv;
   if(v.type == 2) return v.nv != 0.0;
   return def;
}

string CleanJson(string s)
{
   // strip UTF-8 BOM already decoded as U+FEFF and leading whitespace
   int guard = 0;
   while(StringLen(s) > 0 && guard < 8)
   {
      ushort c = StringGetCharacter(s, 0);
      if(c == 0xFEFF || c == 32 || c == 9 || c == 10 || c == 13)
      {
         s = StringSubstr(s, 1);
         guard++;
      }
      else break;
   }
   return s;
}

//+------------------------------------------------------------------+
//| State reset + parsing                                            |
//+------------------------------------------------------------------+
void ResetState()
{
   g_st.valid = false;
   g_st.seq = 0;
   g_st.mode = "PAPER";
   g_st.auto_on = false;
   g_st.paused = true;
   g_st.agi_mode = "PAUSED";
   g_st.symbol = _Symbol;
   g_st.timeframe = EnumToString(_Period);
   g_st.fcc_status = "OFFLINE";
   g_st.fcc_model = "";
   g_st.fcc_latency = 0.0;
   g_st.fcc_error = "";
   g_st.equity = 0.0; g_st.balance = 0.0; g_st.floating_pnl = 0.0;
   g_st.daily_pnl = 0.0; g_st.daily_pnl_pct = 0.0; g_st.daily_risk_used = 0.0; g_st.daily_loss_limit = 3.0;
   g_st.currency = "USD";
   g_st.regime = "UNCERTAIN";
   g_st.votes_bull = 0; g_st.votes_bear = 0; g_st.votes_neutral = 0;
   g_st.confidence = 0.0; g_st.uncertainty = 1.0;
   g_st.council_action = "WAIT";
   g_st.rationale = "";
   g_st.memory_note = "";
   g_st.lessons_used = "";
   g_st.proposed_action = "WAIT"; g_st.action = "WAIT";
   g_st.entry = 0.0; g_st.sl = 0.0; g_st.tp = 0.0; g_st.lot = 0.0;
   g_st.risk_pct = 0.0; g_st.risk_amount = 0.0; g_st.rr = 0.0;
   g_st.sl_dist = 0.0; g_st.tp_dist = 0.0;
   g_st.veto = false; g_st.veto_reasons = "";
   g_st.advisory_only = false; g_st.executed = false; g_st.ticket = 0;
   g_st.cycle_interval = 60.0; g_st.next_cycle_ts = 0.0; g_st.last_cycle_ts = 0.0;
   g_st.cycle_count = 0; g_st.last_trigger = "";
   g_st.kill_switch = false; g_st.paper_only = true; g_st.live_armed = false; g_st.live_exec_enabled = false;
   g_st.max_risk_pct = 0.5; g_st.max_daily_loss_pct = 3.0; g_st.max_spread = 0.6;
   g_st.min_confidence = 0.55; g_st.max_uncertainty = 0.55; g_st.max_positions = 1;
   g_st.generated_at = "";
   ArrayResize(g_roles, 0);
   ArrayResize(g_positions, 0);
   ArrayResize(g_events, 0);
   ArrayResize(g_curve, 0);
}

bool ParseState(const string js_in)
{
   string js = CleanJson(js_in);
   if(StringLen(js) < 10) return false;
   int p = 0;
   JVal *root = JP_ParseValue(js, p);
   if(root == NULL || root.type != 5) { if(CheckPointer(root) == POINTER_DYNAMIC) delete root; return false; }
   if(JStr(root, "schema", "") != "onchart_state") { delete root; return false; }

   ResetState();
   g_st.valid = true;
   g_st.seq = JInt(root, "seq", 0);
   g_st.mode = JStr(root, "mode", "PAPER");
   g_st.auto_on = JBool(root, "auto", false);
   g_st.paused = JBool(root, "paused", true);
   g_st.agi_mode = JStr(root, "agi_mode", "PAUSED");
   g_st.symbol = JStr(root, "symbol", _Symbol);
   g_st.timeframe = JStr(root, "timeframe", "M15");
   g_st.generated_at = JStr(root, "generated_at", "");

   JVal *fcc = JGet(root, "fcc");
   if(fcc != NULL)
   {
      g_st.fcc_status = JStr(fcc, "status", "OFFLINE");
      g_st.fcc_model = JStr(fcc, "model", "");
      g_st.fcc_latency = JNum(fcc, "latency_ms", 0.0);
      g_st.fcc_error = JStr(fcc, "error", "");
   }

   JVal *acc = JGet(root, "account");
   if(acc != NULL)
   {
      g_st.equity = JNum(acc, "equity", 0.0);
      g_st.balance = JNum(acc, "balance", 0.0);
      g_st.floating_pnl = JNum(acc, "floating_pnl", 0.0);
      g_st.daily_pnl = JNum(acc, "daily_pnl", 0.0);
      g_st.daily_pnl_pct = JNum(acc, "daily_pnl_pct", 0.0);
      g_st.daily_risk_used = JNum(acc, "daily_risk_used_pct", 0.0);
      g_st.daily_loss_limit = JNum(acc, "daily_loss_limit_pct", 3.0);
      g_st.currency = JStr(acc, "currency", "USD");
   }

   JVal *council = JGet(root, "council");
   if(council != NULL)
   {
      g_st.regime = JStr(council, "regime", "UNCERTAIN");
      g_st.confidence = JNum(council, "confidence", 0.0);
      g_st.uncertainty = JNum(council, "uncertainty", 1.0);
      g_st.council_action = JStr(council, "action", "WAIT");
      g_st.rationale = JStr(council, "rationale", "");
      g_st.memory_note = JStr(council, "memory_note", "");
      JVal *votes = JGet(council, "votes");
      if(votes != NULL)
      {
         g_st.votes_bull = (int)JInt(votes, "bull", 0);
         g_st.votes_bear = (int)JInt(votes, "bear", 0);
         g_st.votes_neutral = (int)JInt(votes, "neutral", 0);
      }
      JVal *rolesN = JGet(council, "roles");
      if(rolesN != NULL && rolesN.type == 4)
      {
         int n = rolesN.cnt;
         ArrayResize(g_roles, n);
         for(int i = 0; i < n; i++)
         {
            JVal *r = rolesN.At(i);
            g_roles[i].role = JStr(r, "role", "");
            g_roles[i].stance = JStr(r, "stance", "NEUTRAL");
            g_roles[i].confidence = JNum(r, "confidence", 0.0);
            g_roles[i].summary = JStr(r, "summary", "");
         }
      }
      JVal *lessons = JGet(council, "lessons_used");
      if(lessons != NULL && lessons.type == 4)
      {
         string joined = "";
         for(int i = 0; i < lessons.cnt; i++)
         {
            JVal *lv = lessons.At(i);
            if(lv != NULL && lv.type == 3 && StringLen(lv.sv) > 0)
            {
               if(joined != "") joined += " | ";
               joined += lv.sv;
            }
         }
         g_st.lessons_used = joined;
      }
   }

   JVal *prop = JGet(root, "proposal");
   if(prop != NULL)
   {
      g_st.proposed_action = JStr(prop, "proposed_action", "WAIT");
      g_st.action = JStr(prop, "action", "WAIT");
      g_st.entry = JNum(prop, "entry", 0.0);
      g_st.sl = JNum(prop, "sl", 0.0);
      g_st.tp = JNum(prop, "tp", 0.0);
      g_st.lot = JNum(prop, "lot", 0.0);
      g_st.risk_pct = JNum(prop, "risk_pct", 0.0);
      g_st.risk_amount = JNum(prop, "risk_amount", 0.0);
      g_st.rr = JNum(prop, "rr", 0.0);
      g_st.sl_dist = JNum(prop, "sl_distance", 0.0);
      g_st.tp_dist = JNum(prop, "tp_distance", 0.0);
      g_st.veto = JBool(prop, "veto", false);
      g_st.advisory_only = JBool(prop, "advisory_only", false);
      g_st.executed = JBool(prop, "executed", false);
      g_st.ticket = JInt(prop, "ticket", 0);
      JVal *vr = JGet(prop, "veto_reasons");
      if(vr != NULL && vr.type == 4)
      {
         string reasons = "";
         for(int i = 0; i < vr.cnt; i++)
         {
            JVal *rv = vr.At(i);
            if(rv != NULL && rv.type == 3)
            {
               if(reasons != "") reasons += ", ";
               reasons += rv.sv;
            }
         }
         g_st.veto_reasons = reasons;
      }
   }

   JVal *posN = JGet(root, "positions");
   if(posN != NULL && posN.type == 4)
   {
      int n = posN.cnt;
      ArrayResize(g_positions, n);
      for(int i = 0; i < n; i++)
      {
         JVal *po = posN.At(i);
         g_positions[i].ticket = JInt(po, "ticket", 0);
         g_positions[i].symbol = JStr(po, "symbol", g_st.symbol);
         g_positions[i].side = JStr(po, "side", "BUY");
         g_positions[i].lot = JNum(po, "lot", 0.0);
         g_positions[i].entry = JNum(po, "entry", 0.0);
         g_positions[i].sl = JNum(po, "sl", 0.0);
         g_positions[i].tp = JNum(po, "tp", 0.0);
         g_positions[i].pnl = JNum(po, "pnl", 0.0);
         g_positions[i].opened_ts = JNum(po, "opened_ts", 0.0);
      }
   }

   JVal *curveN = JGet(root, "equity_curve");
   if(curveN != NULL && curveN.type == 4)
   {
      int n = curveN.cnt;
      ArrayResize(g_curve, n);
      for(int i = 0; i < n; i++)
      {
         JVal *cv = curveN.At(i);
         g_curve[i] = (cv != NULL && cv.type == 2) ? cv.nv : 0.0;
      }
   }

   JVal *evN = JGet(root, "events");
   if(evN != NULL && evN.type == 4)
   {
      int n = evN.cnt;
      ArrayResize(g_events, n);
      for(int i = 0; i < n; i++)
      {
         JVal *ev = evN.At(i);
         g_events[i].level = JStr(ev, "level", "INFO");
         g_events[i].msg = JStr(ev, "msg", "");
         g_events[i].ts_epoch = JNum(ev, "ts_epoch", 0.0);
      }
   }

   JVal *cyc = JGet(root, "cycle");
   if(cyc != NULL)
   {
      g_st.cycle_interval = JNum(cyc, "interval_sec", 60.0);
      g_st.next_cycle_ts = JNum(cyc, "next_cycle_ts", 0.0);
      g_st.last_cycle_ts = JNum(cyc, "last_cycle_ts", 0.0);
      g_st.cycle_count = (int)JInt(cyc, "cycle_count", 0);
      g_st.last_trigger = JStr(cyc, "last_trigger", "");
   }

   JVal *saf = JGet(root, "safety");
   if(saf != NULL)
   {
      g_st.kill_switch = JBool(saf, "kill_switch", false);
      g_st.paper_only = JBool(saf, "paper_only", true);
      g_st.live_armed = JBool(saf, "live_armed", false);
      g_st.live_exec_enabled = JBool(saf, "live_execution_enabled", false);
      g_st.max_risk_pct = JNum(saf, "max_risk_pct", 0.5);
      g_st.max_daily_loss_pct = JNum(saf, "max_daily_loss_pct", 3.0);
      g_st.max_spread = JNum(saf, "max_spread", 0.6);
      g_st.min_confidence = JNum(saf, "min_confidence", 0.55);
      g_st.max_uncertainty = JNum(saf, "max_uncertainty", 0.55);
      g_st.max_positions = (int)JInt(saf, "max_positions", 1);
   }

   delete root;
   return true;
}

//+------------------------------------------------------------------+
//| Theme + small formatting helpers                                 |
//+------------------------------------------------------------------+
void ApplyTheme()
{
   bool light = false;
   if(InpThemeMode == 1) light = false;
   else if(InpThemeMode == 2) light = true;
   else
   {
      color bg = (color)ChartGetInteger(0, CHART_COLOR_BACKGROUND);
      int r = (int)(bg & 0xFF);
      int g = (int)((bg >> 8) & 0xFF);
      int b = (int)((bg >> 16) & 0xFF);
      int lum = (r * 3 + g * 6 + b) / 10;
      light = (lum > 128);
   }
   if(light)
   {
      C_BG = C'247,249,252'; C_PANEL = C'255,255,255'; C_PANEL2 = C'237,242,248';
      C_BORDER = C'201,212,226'; C_TEXT = C'22,30,42'; C_DIM = C'94,108,126';
      C_GRID = C'220,228,238';
      C_GREEN = C'18,146,70'; C_RED = C'200,44,34'; C_AMBER = C'186,118,6';
      C_BLUE = C'24,104,210'; C_PURPLE = C'108,66,200'; C_BTN = C'236,241,247';
      C_ZONE_TP = C'214,240,222'; C_ZONE_SL = C'250,219,216'; C_ACCENT = C_BLUE;
   }
   else
   {
      C_BG = C'15,19,27'; C_PANEL = C'22,28,40'; C_PANEL2 = C'31,39,54';
      C_BORDER = C'52,65,88'; C_TEXT = C'232,239,248'; C_DIM = C'146,160,180';
      C_GRID = C'42,53,71';
      C_GREEN = C'46,204,113'; C_RED = C'236,78,66'; C_AMBER = C'245,168,38';
      C_BLUE = C'76,166,255'; C_PURPLE = C'156,122,255'; C_BTN = C'36,46,64';
      C_ZONE_TP = C'15,48,33'; C_ZONE_SL = C'54,22,25'; C_ACCENT = C_BLUE;
   }
}

uint A(color clr, uchar alpha = 255)
{
   return ColorToARGB(clr, alpha);
}

string FormatMoney(const double v)
{
   bool neg = (v < -1e-9);
   double a = MathAbs(v);
   long cents = (long)MathRound(a * 100.0);
   long whole = cents / 100;
   int frac = (int)(cents % 100);
   string ws = IntegerToString(whole);
   string grp = "";
   int n = StringLen(ws);
   for(int i = 0; i < n; i++)
   {
      grp += StringSubstr(ws, i, 1);
      int rem = n - i - 1;
      if(rem > 0 && rem % 3 == 0) grp += ",";
   }
   return (neg ? "-" : "") + grp + "." + StringFormat("%02d", frac);
}

string FormatSignedMoney(const double v)
{
   if(v > 0.0) return "+" + FormatMoney(v);
   return FormatMoney(v);
}

string FormatPrice(const double v)
{
   if(v <= 0.0) return "—";
   return DoubleToString(v, 2);
}

string ShortTimeUTC(const double epoch)
{
   if(epoch <= 0.0) return "--:--";
   string s = TimeToString((datetime)epoch, TIME_MINUTES);
   if(StringLen(s) >= 5) return StringSubstr(s, StringLen(s) - 5);
   return s;
}

string ChartTfName()
{
   string s = EnumToString(_Period);
   StringReplace(s, "PERIOD_", "");
   return s;
}

string ShortModel(const string m)
{
   if(m == "") return "—";
   string s = m;
   int pos = StringFind(s, "/");
   while(pos >= 0)
   {
      s = StringSubstr(s, pos + 1);
      pos = StringFind(s, "/");
   }
   if(StringLen(s) > 24) s = StringSubstr(s, 0, 21) + "...";
   return s;
}

color ActColor(const string action)
{
   string a = action;
   StringToUpper(a);
   if(a == "BUY") return C_GREEN;
   if(a == "SELL") return C_RED;
   if(a == "CLOSE") return C_PURPLE;
   if(a == "WAIT") return C_AMBER;
   return C_DIM;
}

color LevelColor(const string level)
{
   string l = level;
   StringToUpper(l);
   if(l == "ERROR") return C_RED;
   if(l == "VETO") return C_RED;
   if(l == "WARN") return C_AMBER;
   if(l == "TRADE") return C_BLUE;
   return C_TEXT;
}

color AgiColor()
{
   if(g_st.agi_mode == "AUTO") return C_GREEN;
   if(g_st.agi_mode == "PAPER") return C_BLUE;
   if(g_st.agi_mode == "LIVE") return C_RED;
   if(g_st.agi_mode == "PAUSED") return C_AMBER;
   return C_DIM;
}

//+------------------------------------------------------------------+
//| Canvas helpers                                                   |
//+------------------------------------------------------------------+
void CanvasSetFont(CCanvas &c, const int px, const bool bold = false)
{
   if(bold) c.FontSet("Segoe UI Semibold", -px, 0, 0);
   else c.FontSet("Segoe UI", -px, 0, 0);
}

void CanvasText(CCanvas &c, const int x, const int y, const string text, const color clr,
                const int px, const uint align = TA_LEFT|TA_TOP, const bool bold = false)
{
   CanvasSetFont(c, px, bold);
   c.TextOut(x, y, text, A(clr), align);
   CanvasSetFont(c, px, false);
}

int TextW(CCanvas &c, const string text, const int px, const bool bold = false)
{
   CanvasSetFont(c, px, bold);
   return c.TextWidth(text);
}

string FitText(CCanvas &c, const string text, const int maxPx, const int px, const bool bold = false)
{
   CanvasSetFont(c, px, bold);
   if(c.TextWidth(text) <= maxPx) return text;
   string t = text;
   int n = StringLen(t);
   while(n > 1)
   {
      t = StringSubstr(t, 0, n);
      if(c.TextWidth(t + "...") <= maxPx) break;
      n--;
   }
   return t + "...";
}

void WrapText(CCanvas &c, const string text, const int maxW, const int px, string &lines[])
{
   ArrayResize(lines, 0);
   CanvasSetFont(c, px, false);
   string words[];
   int n = StringSplit(text, 32, words);
   string cur = "";
   for(int i = 0; i < n; i++)
   {
      string w = words[i];
      if(w == "") continue;
      string trial = (cur == "") ? w : cur + " " + w;
      if(cur != "" && c.TextWidth(trial) > maxW)
      {
         int k = ArraySize(lines);
         ArrayResize(lines, k + 1);
         lines[k] = cur;
         cur = w;
      }
      else cur = trial;
   }
   if(cur != "")
   {
      int k = ArraySize(lines);
      ArrayResize(lines, k + 1);
      lines[k] = cur;
   }
}

bool CanvasReady(CCanvas &c, const string name, const int x, const int y, const int w, const int h,
                 bool &on, int &cw, int &ch, int &cx, int &cy)
{
   if(w < 8 || h < 8) return false;
   if(on && cw == w && ch == h && cx == x && cy == y) return true;
   if(on)
   {
      c.Destroy();
      on = false;
   }
   if(!c.CreateBitmapLabel(name, x, y, w, h, COLOR_FORMAT_ARGB_NORMALIZE)) return false;
   on = true;
   cw = w; ch = h; cx = x; cy = y;
   ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
   ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   ObjectSetInteger(0, name, OBJPROP_BACK, false);
   ObjectSetInteger(0, name, OBJPROP_ZORDER, 0);
   return true;
}

void DrawSectionLabel(CCanvas &c, const int x, const int y, const string text, const int maxW = 300)
{
   CanvasText(c, x, y, FitText(c, text, maxW, 10, true), C_DIM, 10, TA_LEFT|TA_TOP, true);
}

//+------------------------------------------------------------------+
//| HUD (top bar)                                                    |
//+------------------------------------------------------------------+
void DrawHud()
{
   int chartW = (int)ChartGetInteger(0, CHART_WIDTH_IN_PIXELS);
   if(chartW < 140) return;
   int x = 8, y = InpHudY, w = MathMax(120, chartW - 16), h = 30;
   if(!CanvasReady(g_hud, "AGIOC_HUD", x, y, w, h, g_hud_on, g_hud_w, g_hud_h, g_hud_x, g_hud_y)) return;
   g_hud.Erase(0);
   g_hud.FillRectangle(0, 0, w - 1, h - 1, A(C_BG, 246));
   g_hud.Rectangle(0, 0, w - 1, h - 1, A(C_BORDER));
   g_hud.FillRectangle(0, 0, 3, h - 1, A(C_ACCENT));

   int ty = 8, px = InpFontSize;
   bool ok = g_connected && g_st.valid;
   string right = "";
   color rclr = C_TEXT;
   if(ok)
   {
      right = "Vốn " + FormatMoney(g_st.equity) + "  ·  Nổi " + FormatSignedMoney(g_st.floating_pnl)
              + "  ·  Ngày " + StringFormat("%+.2f%%", g_st.daily_pnl_pct)
              + "  ·  Rủi ro " + StringFormat("%.0f%%", g_st.daily_risk_used);
      if(g_st.daily_pnl < -1e-9)
         rclr = (g_st.daily_risk_used >= 80.0) ? C_RED : ((g_st.daily_risk_used >= 40.0) ? C_AMBER : C_TEXT);
   }
   int rightW = (right != "") ? TextW(g_hud, right, px, false) : 0;
   if(rightW > w * 0.55)
   {
      right = "Vốn " + FormatMoney(g_st.equity) + "  ·  Nổi " + FormatSignedMoney(g_st.floating_pnl);
      rightW = TextW(g_hud, right, px, false);
   }
   int rightX = w - 10 - rightW;
   int limitX = (right != "") ? (rightX - 12) : (w - 10);
   int cx = 12;

   // 1) symbol · timeframe
   string symtf = (ok ? g_st.symbol : _Symbol) + " · " + (ok ? g_st.timeframe : ChartTfName());
   int dotW = TextW(g_hud, "●", px, false);
   if(cx + dotW + 4 + TextW(g_hud, symtf, px, true) < limitX)
   {
      CanvasText(g_hud, cx, ty, "●", ok ? C_BLUE : C_DIM, px);
      CanvasText(g_hud, cx + dotW + 4, ty, symtf, C_TEXT, px, TA_LEFT|TA_TOP, true);
      cx += dotW + 4 + TextW(g_hud, symtf, px, true) + 12;
   }

   // 2) FCC status
   string fccTxt = "○ BRIDGE OFFLINE";
   color fccClr = C_RED;
   if(ok)
   {
      if(g_st.fcc_status == "LIVE")
      {
         fccTxt = StringFormat("● FCC LIVE %.0fms", g_st.fcc_latency);
         fccClr = C_GREEN;
      }
      else
      {
         fccTxt = "○ FCC OFFLINE";
         fccClr = C_RED;
      }
   }
   int fccW = TextW(g_hud, fccTxt, px, false);
   if(cx + fccW < limitX)
   {
      CanvasText(g_hud, cx, ty, fccTxt, fccClr, px);
      cx += fccW + 12;
   }

   // 3) AGI mode badge
   string agiTxt;
   color agiClr;
   if(!ok) { agiTxt = "AGI OFFLINE"; agiClr = C_DIM; }
   else
   {
      agiTxt = "AGI " + g_st.agi_mode + " [" + g_st.mode + "]";
      agiClr = AgiColor();
   }
   int agiW = TextW(g_hud, agiTxt, px, true);
   if(cx + agiW + 12 < limitX)
   {
      g_hud.FillRectangle(cx, ty - 2, cx + agiW + 8, ty + px + 1, A(C_PANEL2));
      g_hud.Rectangle(cx, ty - 2, cx + agiW + 8, ty + px + 1, A(C_GRID));
      CanvasText(g_hud, cx + 4, ty, agiTxt, agiClr, px, TA_LEFT|TA_TOP, true);
      cx += agiW + 14;
   }

   // 4) right summary
   if(right != "" && rightX > cx + 10)
      CanvasText(g_hud, rightX, ty, right, rclr, px);
   g_hud.Update();
}

//+------------------------------------------------------------------+
//| Vote bars (canvas)                                               |
//+------------------------------------------------------------------+
void DrawVoteBar(CCanvas &c, const int xLabel, const int x0, const int x1, const int y,
                 const string label, const int count, const int total, const color clr)
{
   CanvasText(c, xLabel, y - 3, label, clr, 10, TA_LEFT|TA_TOP, true);
   int bh = 8;
   c.FillRectangle(x0, y, x1, y + bh, A(C_PANEL2));
   c.Rectangle(x0, y, x1, y + bh, A(C_GRID));
   int wmax = x1 - x0;
   int fw = (int)MathRound((double)wmax * (double)count / (double)MathMax(1, total));
   if(count > 0 && fw < 2) fw = 2;
   if(fw > 0) c.FillRectangle(x0 + 1, y + 1, x0 + fw, y + bh - 1, A(clr));
   CanvasText(c, x1 + 8, y - 3, IntegerToString(count), (count > 0) ? clr : C_DIM, 11, TA_LEFT|TA_TOP, true);
}

//+------------------------------------------------------------------+
//| Key/value two-column cell (canvas)                               |
//+------------------------------------------------------------------+
void DrawKv(CCanvas &c, const int x, const int y, const int colW, const string key,
            const string val, const color vclr)
{
   CanvasText(c, x, y + 1, key, C_DIM, 10);
   int vw = TextW(c, val, 11, true);
   int vx = x + colW - 2 - vw;
   int kw = TextW(c, key, 10, false);
   if(vx < x + kw + 6) vx = x + kw + 6;
   CanvasText(c, vx, y, val, vclr, 11, TA_LEFT|TA_TOP, true);
}

//+------------------------------------------------------------------+
//| Main AGI panel (canvas)                                          |
//+------------------------------------------------------------------+
void DrawOfflinePanel(CCanvas &c, const int panelW, const int panelH)
{
   int titleMax = panelW - (g_collapsed ? 110 : 24);
   CanvasText(c, 12, 7, FitText(c, "AGI ON-CHART  ·  BRIDGE OFFLINE", titleMax, 12, true), C_RED, 12, TA_LEFT|TA_TOP, true);
   c.FillRectangle(0, 30, panelW - 1, 30, A(C_GRID));
   if(g_collapsed || panelH < 80) return;
   string linesTxt[6];
   linesTxt[0] = "⚠ Không kết nối được bridge AGI (HTTP " + InpBridgeUrl + " hoặc file IPC).";
   linesTxt[1] = "Chạy bridge (mock demo):  python -m gold_trading_system.onchart.bridge --mock";
   linesTxt[2] = "Hoặc chế độ thật:         python -m gold_trading_system.onchart.bridge --port 8787 --ipc-dir <MQL5\\Files>";
   linesTxt[3] = "WebRequest whitelist: Tools → Options → Expert Advisors → thêm " + InpBridgeUrl;
   linesTxt[4] = "File IPC fallback: bridge tự ghi " + InpStateFile + " vào MQL5\\Files, EA ghi " + InpCmdFile + ".";
   linesTxt[5] = "Chưa có lệnh nào được gửi. Hệ thống chỉ hiển thị WAIT cho tới khi kết nối lại.";
   int y = 42;
   string wrapped[];
   for(int i = 0; i < 6; i++)
   {
      WrapText(c, linesTxt[i], panelW - 26, 11, wrapped);
      for(int j = 0; j < ArraySize(wrapped); j++)
      {
         if(y > panelH - 18) break;
         CanvasText(c, 12, y, wrapped[j], (i == 0 || i == 5) ? C_TEXT : C_DIM, 11);
         y += 16;
      }
      y += 3;
   }
   if(g_parse_error != "")
   {
      if(y < panelH - 18) CanvasText(c, 12, y, FitText(c, "Parse error: " + g_parse_error, panelW - 26, 10), C_RED, 10);
   }
   if(g_st.seq > 0 && g_connected)
      CanvasText(c, panelW - 12 - TextW(c, "seq " + IntegerToString(g_st.seq), 10), 9,
                 "seq " + IntegerToString(g_st.seq), C_DIM, 10);
}

void DrawPanel()
{
   int chartW = (int)ChartGetInteger(0, CHART_WIDTH_IN_PIXELS);
   int chartH = (int)ChartGetInteger(0, CHART_HEIGHT_IN_PIXELS);
   int panelX = InpPanelX;
   int panelY = InpPanelY;
   int panelW = MathMin(InpCanvasWidth, MathMax(288, chartW - 2 * InpPanelX));
   int availH = chartH - panelY - 80;
   int panelH;
   if(g_collapsed) panelH = 32;
   else
   {
      panelH = (int)MathMin(456, MathMax(300, availH));
      if(availH < 300) panelH = (int)MathMax(200, availH);
   }
   g_layout_panel_x = panelX; g_layout_panel_y = panelY;
   g_layout_panel_w = panelW; g_layout_panel_h = panelH;

   if(!CanvasReady(g_panel, "AGIOC_PANEL", panelX, panelY, panelW, panelH, g_panel_on, g_panel_w, g_panel_h, g_panel_x, g_panel_y)) return;
   g_panel.Erase(0);
   g_panel.FillRectangle(0, 0, panelW - 1, panelH - 1, A(C_PANEL, 252));
   g_panel.Rectangle(0, 0, panelW - 1, panelH - 1, A(C_BORDER));
   g_panel.FillRectangle(0, 0, panelW - 1, 2, A(C_ACCENT));

   bool ok = g_connected && g_st.valid;
   if(!ok)
   {
      DrawOfflinePanel(g_panel, panelW, panelH);
      g_panel.Update();
      return;
   }

   int collapseW = 92;
   int rightLimit = panelW - collapseW - 14; // space before collapse button
   if(g_collapsed)
   {
      CanvasText(g_panel, 12, 8, "AGI", C_TEXT, 12, TA_LEFT|TA_TOP, true);
      string line = g_st.agi_mode + " [" + g_st.mode + "]  ·  " + g_st.action
                    + (g_st.executed ? " #" + IntegerToString(g_st.ticket) : "")
                    + "  ·  " + g_st.regime
                    + StringFormat("  ·  conf %.0f%%", g_st.confidence * 100.0)
                    + "  ·  " + ShortModel(g_st.fcc_model);
      CanvasText(g_panel, 42, 9, FitText(g_panel, line, rightLimit - 46, 10), ActColor(g_st.action), 10);
      g_panel.Update();
      return;
   }

   // ---- Header -------------------------------------------------------
   string title = "AGI ON-CHART · HỘI ĐỒNG";
   string sub = "seq " + IntegerToString(g_st.seq) + " · " + ShortTimeUTC(g_st.last_cycle_ts) + " UTC";
   int titleW = TextW(g_panel, title, 12, true);
   int subW = TextW(g_panel, sub, 9);
   int titleMax = rightLimit - 12;
   if(12 + titleW + 8 + subW > rightLimit)
   {
      title = FitText(g_panel, title, titleMax, 12, true);
      titleW = TextW(g_panel, title, 12, true);
      if(12 + titleW + 8 + subW > rightLimit) sub = "";
   }
   CanvasText(g_panel, 12, 7, title, C_TEXT, 12, TA_LEFT|TA_TOP, true);
   if(sub != "")
      CanvasText(g_panel, rightLimit - subW, 11, sub, C_DIM, 9);

   // ---- Votes --------------------------------------------------------
   if(panelH >= 220)
   {
      int y = 34;
      string regTxt = "REGIME: " + g_st.regime;
      int regW = TextW(g_panel, regTxt, 10, true);
      DrawSectionLabel(g_panel, 12, y, FitText(g_panel, "BỎ PHIẾU HỘI ĐỒNG", panelW - 24 - regW - 10, 10, true), 400);
      CanvasText(g_panel, panelW - 12 - regW, y - 1, regTxt, C_BLUE, 10, TA_LEFT|TA_TOP, true);
      int total = g_st.votes_bull + g_st.votes_bear + g_st.votes_neutral;
      if(total < 1) total = 1;
      int x0 = 12 + 82;
      int x1 = panelW - 46;
      if(x1 > x0 + 24)
      {
         DrawVoteBar(g_panel, 12, x0, x1, 52, "▲ BULL", g_st.votes_bull, total, C_GREEN);
         DrawVoteBar(g_panel, 12, x0, x1, 70, "▼ BEAR", g_st.votes_bear, total, C_RED);
         DrawVoteBar(g_panel, 12, x0, x1, 88, "● NEUTRAL", g_st.votes_neutral, total, C_DIM);
      }
      g_panel.FillRectangle(0, 100, panelW - 1, 100, A(C_GRID));
   }

   // ---- Confidence gauge --------------------------------------------
   if(panelH >= 260)
   {
      string confTxt = StringFormat("Độ tin cậy %.0f%%   ·   Bất định %.0f%%", g_st.confidence * 100.0, g_st.uncertainty * 100.0);
      color confClr = (g_st.confidence >= 0.70 && g_st.uncertainty <= 0.35) ? C_GREEN
                      : ((g_st.confidence >= g_st.min_confidence && g_st.uncertainty <= g_st.max_uncertainty) ? C_AMBER : C_RED);
      CanvasText(g_panel, 12, 106, confTxt, confClr, 11, TA_LEFT|TA_TOP, true);
      int gx0 = 12, gx1 = panelW - 12, gy = 126, gh = 9;
      g_panel.FillRectangle(gx0, gy, gx1, gy + gh, A(C_PANEL2));
      g_panel.Rectangle(gx0, gy, gx1, gy + gh, A(C_GRID));
      int gw = gx1 - gx0;
      int fw = (int)MathRound((double)gw * MathMax(0.0, MathMin(1.0, g_st.confidence)));
      if(fw > 0) g_panel.FillRectangle(gx0 + 1, gy + 1, gx0 + fw, gy + gh - 1, A(confClr));
      int tx = gx0 + (int)MathRound((double)gw * MathMax(0.0, MathMin(1.0, g_st.min_confidence)));
      g_panel.LineVertical(tx, gy - 3, gy + gh + 3, A(C_TEXT));
      string note = StringFormat("Ngưỡng abstain: conf ≥ %.0f%% và bất định ≤ %.0f%% (dưới ngưỡng → WAIT)",
                                 g_st.min_confidence * 100.0, g_st.max_uncertainty * 100.0);
      CanvasText(g_panel, 12, 139, FitText(g_panel, note, panelW - 24, 9), C_DIM, 9);
      g_panel.FillRectangle(0, 154, panelW - 1, 154, A(C_GRID));
   }

   // ---- Proposal -----------------------------------------------------
   if(panelH >= 300)
   {
      int y = 160;
      string act = g_st.action;
      color ac = ActColor(act);
      string head = "ĐỀ XUẤT: " + act;
      CanvasText(g_panel, 12, y, head, ac, 15, TA_LEFT|TA_TOP, true);
      int hw = TextW(g_panel, head, 15, true);
      int altW = 0;
      string alt = "";
      if(g_st.proposed_action != act && g_st.proposed_action != "WAIT")
      {
         alt = "(hội đồng: " + g_st.proposed_action + ")";
         altW = TextW(g_panel, alt, 10) + 8;
         CanvasText(g_panel, 12 + hw + 8, y + 4, alt, C_DIM, 10);
      }
      string stat = "";
      color statClr = C_DIM;
      if(g_st.veto) { stat = "● VETO RISK"; statClr = C_RED; }
      else if(g_st.executed) { stat = "● ĐÃ VÀO PAPER #" + IntegerToString(g_st.ticket); statClr = C_BLUE; }
      else if(g_st.advisory_only) { stat = "● CHỈ THAM KHẢO"; statClr = C_AMBER; }
      else { stat = "● CHỜ TÍN HIỆU"; statClr = C_DIM; }
      int statMax = panelW - 24 - hw - altW;
      if(statMax > 30)
      {
         stat = FitText(g_panel, stat, statMax, 10, true);
         CanvasText(g_panel, panelW - 12 - TextW(g_panel, stat, 10, true), y + 5, stat, statClr, 10, TA_LEFT|TA_TOP, true);
      }

      int colGap = 14;
      int colW = (panelW - 24 - colGap) / 2;
      int lx = 12, rx = 12 + colW + colGap;
      bool hasPlan = (g_st.entry > 0.0 && g_st.sl > 0.0 && g_st.tp > 0.0);
      string entryV = hasPlan ? FormatPrice(g_st.entry) : "—";
      string lotV = (g_st.lot > 0.0) ? StringFormat("%.2f lot", g_st.lot) : "—";
      double slD = (hasPlan && g_st.entry > 0.0) ? MathAbs(g_st.entry - g_st.sl) : 0.0;
      double tpD = (hasPlan && g_st.entry > 0.0) ? MathAbs(g_st.tp - g_st.entry) : 0.0;
      string slV = hasPlan ? FormatPrice(g_st.sl) + StringFormat(" (-%.2f$)", slD) : "—";
      string tpV = hasPlan ? FormatPrice(g_st.tp) + StringFormat(" (+%.2f$)", tpD) : "—";
      string riskV = (g_st.risk_pct > 0.0) ? StringFormat("%.2f%% · %s", g_st.risk_pct, FormatMoney(g_st.risk_amount)) : "—";
      string rrV = (g_st.rr > 0.0) ? StringFormat("%.2f", g_st.rr) : "—";
      DrawKv(g_panel, lx, y + 22, colW, "Vào lệnh (Entry)", entryV, C_TEXT);
      DrawKv(g_panel, rx, y + 22, colW, "Khối lượng (Lot)", lotV, C_TEXT);
      DrawKv(g_panel, lx, y + 40, colW, "Cắt lỗ (SL)", slV, C_RED);
      DrawKv(g_panel, rx, y + 40, colW, "Chốt lời (TP)", tpV, C_GREEN);
      DrawKv(g_panel, lx, y + 58, colW, "Rủi ro", riskV, C_AMBER);
      DrawKv(g_panel, rx, y + 58, colW, "Tỷ lệ R:R", rrV, C_BLUE);

      if(g_st.veto && g_st.veto_reasons != "")
         CanvasText(g_panel, 12, 236, FitText(g_panel, "VETO: " + g_st.veto_reasons, panelW - 24, 10, true), C_RED, 10, TA_LEFT|TA_TOP, true);
      else if(g_st.rationale != "")
         CanvasText(g_panel, 12, 236, FitText(g_panel, "Lý do: " + g_st.rationale, panelW - 24, 10), C_DIM, 10);
      g_panel.FillRectangle(0, 254, panelW - 1, 254, A(C_GRID));
   }

   // ---- Memory / lessons --------------------------------------------
   bool showMemory = panelH >= 340;
   if(showMemory)
   {
      string mnote = g_st.memory_note;
      if(mnote == "") mnote = g_st.rationale;
      if(mnote == "") mnote = "—";
      CanvasText(g_panel, 12, 262, FitText(g_panel, "Bài học ghi nhớ: " + mnote, panelW - 24, 10), C_TEXT, 10);
      string less = g_st.lessons_used;
      if(less == "") less = "—";
      CanvasText(g_panel, 12, 278, FitText(g_panel, "Kinh nghiệm dùng: " + less, panelW - 24, 10), C_DIM, 10);
      g_panel.FillRectangle(0, 296, panelW - 1, 296, A(C_GRID));
   }

   // ---- Equity sparkline --------------------------------------------
   bool showEquity = panelH >= 406 && ArraySize(g_curve) > 0;
   if(showEquity)
   {
      int n = ArraySize(g_curve);
      double mn = g_curve[0], mx = g_curve[0], peak = g_curve[0];
      for(int i = 1; i < n; i++)
      {
         if(g_curve[i] < mn) mn = g_curve[i];
         if(g_curve[i] > mx) mx = g_curve[i];
         if(g_curve[i] > peak) peak = g_curve[i];
      }
      double last = g_curve[n - 1];
      double dd = (peak > 0.0) ? (last - peak) / peak * 100.0 : 0.0;
      string eqLabel = "ĐƯỜNG VỐN · " + FormatMoney(last) + StringFormat("  ·  DD %.2f%%", dd);
      CanvasText(g_panel, 12, 304, eqLabel, C_TEXT, 10, TA_LEFT|TA_TOP, true);
      string rangeTxt = "cao " + FormatMoney(mx) + " / thấp " + FormatMoney(mn);
      CanvasText(g_panel, panelW - 12 - TextW(g_panel, rangeTxt, 9), 305, rangeTxt, C_DIM, 9);
      int x0 = 12, x1 = panelW - 12, y0 = 320, y1 = 360;
      g_panel.FillRectangle(x0, y0, x1, y1, A(C_PANEL2));
      g_panel.Rectangle(x0, y0, x1, y1, A(C_GRID));
      double span = mx - mn;
      if(span < 1e-9) span = 1.0;
      int prevX = -1, prevY = -1;
      for(int i = 0; i < n; i++)
      {
         double fx = (n > 1) ? (double)i / (double)(n - 1) : 0.0;
         int px = x0 + 2 + (int)MathRound((double)(x1 - x0 - 4) * fx);
         int py = y1 - 3 - (int)MathRound((g_curve[i] - mn) / span * (double)(y1 - y0 - 6));
         if(prevX >= 0) g_panel.Line(prevX, prevY, px, py, A(C_BLUE));
         prevX = px; prevY = py;
      }
      if(prevX >= 0)
      {
         g_panel.FillCircle(prevX, prevY, 3, A(C_BLUE));
         g_panel.Circle(prevX, prevY, 4, A(C_BG));
      }
      g_panel.FillRectangle(0, 364, panelW - 1, 364, A(C_GRID));
   }

   // ---- Event log (anchored to bottom) ------------------------------
   int minLogTop = showEquity ? 366 : (showMemory ? 298 : 256);
   int maxLines = (panelH - minLogTop - 22) / 16;
   if(maxLines < 1) maxLines = 1;
   if(maxLines > 4) maxLines = 4;
   int logHeaderY = panelH - 10 - maxLines * 16 - 16;
   if(logHeaderY < minLogTop) logHeaderY = minLogTop;
   string logTitle = "NHẬT KÝ QUYẾT ĐỊNH";
   CanvasText(g_panel, 12, logHeaderY, logTitle, C_DIM, 10, TA_LEFT|TA_TOP, true);
   int lw = TextW(g_panel, logTitle, 10, true);
   int fccMax = panelW - 12 - (12 + lw + 10);
   if(fccMax > 40)
   {
      string fccInfo = FitText(g_panel, "FCC " + g_st.fcc_status + StringFormat(" %.1fms", g_st.fcc_latency)
                               + " · " + ShortModel(g_st.fcc_model), fccMax, 9);
      CanvasText(g_panel, panelW - 12 - TextW(g_panel, fccInfo, 9), logHeaderY + 1, fccInfo, C_DIM, 9);
   }

   int evN = ArraySize(g_events);
   int ly = logHeaderY + 18;
   int shown = 0;
   for(int i = evN - 1; i >= 0 && shown < maxLines; i--)
   {
      string line = ShortTimeUTC(g_events[i].ts_epoch) + "  [" + g_events[i].level + "]  " + g_events[i].msg;
      line = FitText(g_panel, line, panelW - 24, 10);
      CanvasText(g_panel, 12, ly, line, LevelColor(g_events[i].level), 10);
      ly += 16;
      shown++;
   }
   if(shown == 0)
      CanvasText(g_panel, 12, ly, "Chưa có sự kiện — chờ chu kỳ hội đồng đầu tiên...", C_DIM, 10);

   g_panel.Update();
}

//+------------------------------------------------------------------+
//| Buttons (OBJ_BUTTON)                                             |
//+------------------------------------------------------------------+
void MakeButton(const string name, const int x, const int y, const int w, const int h,
                const string text, const color bg, const color fg, const int fontSize = 9,
                const bool visible = true)
{
   if(ObjectFind(0, name) < 0)
   {
      if(!ObjectCreate(0, name, OBJ_BUTTON, 0, 0, 0)) return;
   }
   ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetInteger(0, name, OBJPROP_XSIZE, w);
   ObjectSetInteger(0, name, OBJPROP_YSIZE, h);
   ObjectSetString(0, name, OBJPROP_TEXT, text);
   ObjectSetString(0, name, OBJPROP_FONT, "Segoe UI Semibold");
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, fontSize);
   ObjectSetInteger(0, name, OBJPROP_COLOR, fg);
   ObjectSetInteger(0, name, OBJPROP_BGCOLOR, bg);
   ObjectSetInteger(0, name, OBJPROP_BORDER_COLOR, C_BORDER);
   ObjectSetInteger(0, name, OBJPROP_STATE, false);
   ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
   ObjectSetInteger(0, name, OBJPROP_SELECTED, false);
   ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   ObjectSetInteger(0, name, OBJPROP_ZORDER, 100);
   ObjectSetInteger(0, name, OBJPROP_BACK, false);
   ObjectSetInteger(0, name, OBJPROP_TIMEFRAMES, visible ? OBJ_ALL_PERIODS : OBJ_NO_PERIODS);
}

void HideButton(const string name)
{
   if(ObjectFind(0, name) >= 0)
      ObjectSetInteger(0, name, OBJPROP_TIMEFRAMES, OBJ_NO_PERIODS);
}

void DrawButtons()
{
   int pw = g_layout_panel_w;
   if(pw < 120) return;
   int px = g_layout_panel_x, py = g_layout_panel_y, ph = g_layout_panel_h;
   bool ok = g_connected && g_st.valid;
   bool show = (!g_collapsed);

   // collapse toggle always visible in header
   MakeButton("AGIOC_BTN_COLLAPSE", px + pw - 98, py + 5, 92, 22,
              g_collapsed ? "▼ MỞ RỘNG" : "▲ THU GỌN", C_BTN, C_TEXT, 8, true);

   int gap = 6;
   int bw = (pw - 2 * gap) / 3;
   int bh = 27;
   int by1 = py + ph + 6;
   int by2 = by1 + bh + 5;

   // Row 1: AUTO toggle | RUN COUNCIL | PAPER/LIVE
   string autoTxt = (ok && g_st.auto_on) ? "■ TẮT AUTO" : "▶ BẬT AUTO";
   color autoFg = (ok && g_st.auto_on) ? C_GREEN : C_TEXT;
   MakeButton("AGIOC_BTN_AUTO", px, by1, bw, bh, autoTxt, C_PANEL2, autoFg, 9, show);

   MakeButton("AGIOC_BTN_COUNCIL", px + bw + gap, by1, bw, bh, "CHẠY COUNCIL", C_PANEL2, C_BLUE, 9, show);

   string modeTxt = (ok && g_st.mode == "LIVE") ? "LIVE → PAPER" : "PAPER → LIVE";
   color modeFg = (ok && g_st.mode == "LIVE") ? C_RED : C_AMBER;
   MakeButton("AGIOC_BTN_MODE", px + 2 * (bw + gap), by1, bw, bh, modeTxt, C_PANEL2, modeFg, 9, show);

   // Row 2: PAUSE/RESUME | CLOSE ALL | KILL SWITCH
   bool paused = ok && (g_st.paused || g_st.kill_switch);
   MakeButton("AGIOC_BTN_PAUSE", px, by2, bw, bh, paused ? "▶ TIẾP TỤC" : "II TẠM DỪNG",
              C_PANEL2, paused ? C_GREEN : C_AMBER, 9, show);
   MakeButton("AGIOC_BTN_CLOSEALL", px + bw + gap, by2, bw, bh, "ĐÓNG TẤT CẢ", C_PANEL2, C_RED, 9, show);
   MakeButton("AGIOC_BTN_KILL", px + 2 * (bw + gap), by2, bw, bh,
              (ok && g_st.kill_switch) ? "● KILL: BẬT" : "○ KILL: TẮT", C_PANEL2,
              (ok && g_st.kill_switch) ? C_RED : C_DIM, 9, show);
}

//+------------------------------------------------------------------+
//| Confirm dialog (canvas + buttons)                                |
//+------------------------------------------------------------------+
void DrawDialog()
{
   if(g_dlg_kind == 0)
   {
      if(g_dlg_on)
      {
         g_dlg.Destroy();
         g_dlg_on = false;
      }
      HideButton("AGIOC_BTN_DLG_CANCEL");
      HideButton("AGIOC_BTN_DLG_OK");
      return;
   }
   int pw = g_layout_panel_w;
   int dw = MathMin(372, MathMax(260, pw - 16));
   int dh = 152;
   int dx = g_layout_panel_x + (pw - dw) / 2;
   int dy = g_layout_panel_y + 128;
   if(dx < 4) dx = 4;
   if(dy < 4) dy = 4;
   if(!CanvasReady(g_dlg, "AGIOC_DLG", dx, dy, dw, dh, g_dlg_on, g_dlg_w, g_dlg_h, g_dlg_x, g_dlg_y)) return;
   g_dlg.Erase(0);
   g_dlg.FillRectangle(0, 0, dw - 1, dh - 1, A(C_BG, 255));
   g_dlg.Rectangle(0, 0, dw - 1, dh - 1, A(C_BORDER));
   g_dlg.Rectangle(1, 1, dw - 2, dh - 2, A(C_BORDER));
   g_dlg.FillRectangle(0, 0, 3, dh - 1, A(C_ACCENT));

   string title = "", body = "", okLabel = "XÁC NHẬN";
   color tc = C_AMBER;
   if(g_dlg_kind == 1)
   {
      title = "ĐÓNG TẤT CẢ VỊ THẾ PAPER?";
      body = "Thao tác này đóng toàn bộ vị thế mô phỏng đang mở trên biểu đồ. Không ảnh hưởng tài khoản thật. Tiếp tục?";
      okLabel = "XÁC NHẬN ĐÓNG";
      tc = C_RED;
   }
   else if(g_dlg_kind == 2)
   {
      title = "CHUYỂN SANG CHẾ ĐỘ LIVE?";
      body = "Chỉ dùng cho tài khoản demo. Bridge hiện chưa gắn live executor nên lệnh LIVE vẫn bị khóa. Tiếp tục sang bước xác nhận lần 2?";
      okLabel = "TIẾP TỤC";
      tc = C_AMBER;
   }
   else if(g_dlg_kind == 3)
   {
      title = "XÁC NHẬN LẦN 2 — BẠN HIỂU RỦI RO?";
      body = "Bạn hiểu rằng LIVE chỉ để hiển thị/kiểm thử và không có lệnh thật nào được gửi đi? Xác nhận lần cuối để bật LIVE.";
      okLabel = "BẬT LIVE";
      tc = C_RED;
   }
   CanvasText(g_dlg, 14, 10, title, tc, 13, TA_LEFT|TA_TOP, true);
   g_dlg.FillRectangle(0, 30, dw - 1, 30, A(C_GRID));
   string lines[];
   WrapText(g_dlg, body, dw - 28, 11, lines);
   int ly = 40;
   for(int i = 0; i < ArraySize(lines); i++)
   {
      if(ly > dh - 54) break;
      CanvasText(g_dlg, 14, ly, lines[i], C_TEXT, 11);
      ly += 16;
   }
   int bh = 28;
   int bw = (dw - 28 - 8) / 2;
   int by = dh - bh - 12;
   MakeButton("AGIOC_BTN_DLG_CANCEL", dx + 14, dy + by, bw, bh, "HỦY", C_BTN, C_TEXT, 9, true);
   MakeButton("AGIOC_BTN_DLG_OK", dx + 14 + bw + 8, dy + by, bw, bh, okLabel, C_PANEL2, tc, 9, true);
   g_dlg.Update();
}

void OpenDialog(const int kind)
{
   g_dlg_kind = kind;
   g_need_redraw = true;
   DrawDialog();
   ChartRedraw();
}

void CloseDialog()
{
   g_dlg_kind = 0;
   DrawDialog();
   ChartRedraw();
}

//+------------------------------------------------------------------+
//| Chart trade overlays (OBJ_TREND / RECTANGLE / ARROW / TEXT)      |
//+------------------------------------------------------------------+
void MakeTrend(const string name, const datetime t1, const double p1, const datetime t2,
               const double p2, const color clr, const ENUM_LINE_STYLE style, const int width = 1)
{
   if(ObjectFind(0, name) < 0)
   {
      if(!ObjectCreate(0, name, OBJ_TREND, 0, t1, p1, t2, p2)) return;
   }
   else
   {
      ObjectMove(0, name, 0, t1, p1);
      ObjectMove(0, name, 1, t2, p2);
   }
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, name, OBJPROP_STYLE, style);
   ObjectSetInteger(0, name, OBJPROP_WIDTH, width);
   ObjectSetInteger(0, name, OBJPROP_RAY_RIGHT, false);
   ObjectSetInteger(0, name, OBJPROP_RAY_LEFT, false);
   ObjectSetInteger(0, name, OBJPROP_BACK, true);
   ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
   ObjectSetInteger(0, name, OBJPROP_SELECTED, false);
   ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   ObjectSetInteger(0, name, OBJPROP_ZORDER, 0);
}

void MakeZone(const string name, const datetime t1, const double p1, const datetime t2,
              const double p2, const color clr)
{
   if(ObjectFind(0, name) < 0)
   {
      if(!ObjectCreate(0, name, OBJ_RECTANGLE, 0, t1, p1, t2, p2)) return;
   }
   else
   {
      ObjectMove(0, name, 0, t1, p1);
      ObjectMove(0, name, 1, t2, p2);
   }
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, name, OBJPROP_BGCOLOR, clr);
   ObjectSetInteger(0, name, OBJPROP_FILL, true);
   ObjectSetInteger(0, name, OBJPROP_BACK, true);
   ObjectSetInteger(0, name, OBJPROP_WIDTH, 1);
   ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
   ObjectSetInteger(0, name, OBJPROP_SELECTED, false);
   ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   ObjectSetInteger(0, name, OBJPROP_ZORDER, 0);
}

void MakeArrowSig(const string name, const datetime t, const double price, const int code,
                  const color clr, const int width = 2)
{
   if(ObjectFind(0, name) < 0)
   {
      if(!ObjectCreate(0, name, OBJ_ARROW, 0, t, price)) return;
   }
   else ObjectMove(0, name, 0, t, price);
   ObjectSetInteger(0, name, OBJPROP_ARROWCODE, code);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, name, OBJPROP_WIDTH, width);
   ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
   ObjectSetInteger(0, name, OBJPROP_SELECTED, false);
   ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   ObjectSetInteger(0, name, OBJPROP_BACK, false);
   ObjectSetInteger(0, name, OBJPROP_ZORDER, 1);
}

void MakeLabel(const string name, const datetime t, const double price, const string text,
               const color clr, const ENUM_ANCHOR_POINT anchor, const int fontSize = 9)
{
   if(ObjectFind(0, name) < 0)
   {
      if(!ObjectCreate(0, name, OBJ_TEXT, 0, t, price)) return;
   }
   else ObjectMove(0, name, 0, t, price);
   ObjectSetString(0, name, OBJPROP_TEXT, text);
   ObjectSetString(0, name, OBJPROP_FONT, "Segoe UI Semibold");
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, fontSize);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetInteger(0, name, OBJPROP_ANCHOR, anchor);
   ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
   ObjectSetInteger(0, name, OBJPROP_SELECTED, false);
   ObjectSetInteger(0, name, OBJPROP_HIDDEN, true);
   ObjectSetInteger(0, name, OBJPROP_BACK, false);
}

void DrawOnePlan(const string pfx, const datetime t1, const datetime t2, const string side,
                 const double entry, const double sl, const double tp, const bool isPlan,
                 const string extra)
{
   bool buy = (side == "BUY");
   color sideClr = buy ? C_GREEN : C_RED;
   ENUM_LINE_STYLE mainStyle = isPlan ? STYLE_DASH : STYLE_SOLID;
   double slD = MathAbs(entry - sl);
   double tpD = MathAbs(tp - entry);
   double slPct = (entry > 0.0) ? slD / entry * 100.0 : 0.0;
   double tpPct = (entry > 0.0) ? tpD / entry * 100.0 : 0.0;

   // trade zones: TP zone (entry..tp) and SL zone (entry..sl)
   MakeZone(pfx + "_ZONE_TP", t1, entry, t2, tp, C_ZONE_TP);
   MakeZone(pfx + "_ZONE_SL", t1, entry, t2, sl, C_ZONE_SL);

   // entry / SL / TP lines
   MakeTrend(pfx + "_L_ENTRY", t1, entry, t2, entry, C_BLUE, mainStyle, isPlan ? 1 : 2);
   MakeTrend(pfx + "_L_SL", t1, sl, t2, sl, C_RED, mainStyle, 1);
   MakeTrend(pfx + "_L_TP", t1, tp, t2, tp, C_GREEN, mainStyle, 1);

   // entry marker arrow near the entry line (stay left of the last bar)
   datetime tArr = t2 - PeriodSeconds(_Period) * 2;
   if(tArr < t1) tArr = t1;
   MakeArrowSig(pfx + "_ARR", tArr, entry, buy ? 233 : 234, sideClr, 2);

   // text labels anchored RIGHT at the last visible bar so they always render
   // inside the chart (extending leftwards over history, never off-screen).
   string planTag = isPlan ? "KẾ HOẠCH " : "";
   string entryTxt = planTag + (buy ? "MUA" : "BÁN") + " " + DoubleToString(entry, 2) + extra;
   string slTxt = "SL " + DoubleToString(sl, 2) + StringFormat("  (-%.2f$ / -%.0f%%)", slD, slPct);
   string tpTxt = "TP " + DoubleToString(tp, 2) + StringFormat("  (+%.2f$ / +%.0f%%)", tpD, tpPct);

   MakeLabel(pfx + "_TXT_ENTRY", t2, entry, entryTxt, C_BLUE, buy ? ANCHOR_RIGHT_LOWER : ANCHOR_RIGHT_UPPER, 9);
   MakeLabel(pfx + "_TXT_SL", t2, sl, slTxt, C_RED, buy ? ANCHOR_RIGHT_UPPER : ANCHOR_RIGHT_LOWER, 9);
   MakeLabel(pfx + "_TXT_TP", t2, tp, tpTxt, C_GREEN, buy ? ANCHOR_RIGHT_LOWER : ANCHOR_RIGHT_UPPER, 9);
}

void DrawOverlays()
{
   // Always remove previous overlays first.
   ObjectsDeleteAll(0, "AGIOC_OV_");
   if(!InpShowTradeLines) return;
   if(!g_connected || !g_st.valid) return;

   int per = PeriodSeconds(_Period);
   if(per <= 0) per = 900;
   datetime curBar = (datetime)(((long)TimeCurrent() / (long)per) * (long)per);
   datetime t1 = curBar - (datetime)(per * 12);
   datetime t2 = curBar;

   int nPos = ArraySize(g_positions);
   if(nPos > 0)
   {
      for(int i = 0; i < nPos && i < 5; i++)
      {
         SPosView p = g_positions[i];
         if(p.entry <= 0.0 || p.sl <= 0.0 || p.tp <= 0.0) continue;
         string pfx = "AGIOC_OV_P" + IntegerToString(i) + "_" + IntegerToString(p.ticket);
         string extra = StringFormat("  |  %s %.2f lot  |  PnL %+.2f", p.side, p.lot, p.pnl);
         DrawOnePlan(pfx, t1, t2, p.side, p.entry, p.sl, p.tp, false, extra);
      }
      return;
   }

   // No live paper position: draw the council plan (entry/SL/TP) when actionable.
   if(g_st.action == "BUY" || g_st.action == "SELL")
   {
      if(g_st.entry > 0.0 && g_st.sl > 0.0 && g_st.tp > 0.0)
      {
         string extra = StringFormat("  |  %.2f lot  |  SL %.2f", g_st.lot, g_st.sl_dist);
         DrawOnePlan("AGIOC_OV_PLAN", t1, t2, g_st.action, g_st.entry, g_st.sl, g_st.tp, true, extra);
      }
   }
}

//+------------------------------------------------------------------+
//| Drawing orchestration                                            |
//+------------------------------------------------------------------+
void RedrawAll(const bool drawOverlays)
{
   DrawHud();
   DrawPanel();
   DrawButtons();
   DrawDialog();
   if(drawOverlays) DrawOverlays();
   ChartRedraw();
}

//+------------------------------------------------------------------+
//| Bridge I/O                                                       |
//+------------------------------------------------------------------+
string HttpGet(const string url)
{
   char data[];
   char result[];
   string rh = "";
   ResetLastError();
   int rc = WebRequest("GET", url, "", "", InpTimeoutMs, data, 0, result, rh);
   if(rc == -1)
   {
      if(!g_warned_net)
      {
         g_warned_net = true;
         PrintFormat("AGI_OnChart: WebRequest GET %s failed (err=%d). Add the URL in Tools->Options->Expert Advisors->Allow WebRequest, or rely on file IPC fallback.", url, GetLastError());
      }
      return "";
   }
   if(rc < 200 || rc >= 300) return "";
   int n = ArraySize(result);
   if(n <= 0) return "";
   return CharArrayToString(result, 0, n, CP_UTF8);
}

string HttpPostJson(const string url, const string body)
{
   char data[];
   char result[];
   string rh = "";
   int len = StringToCharArray(body, data, 0, WHOLE_ARRAY, CP_UTF8);
   if(len > 0 && data[len - 1] == 0) len--;
   string headers = "Content-Type: application/json\r\n";
   ResetLastError();
   int rc = WebRequest("POST", url, headers, "", InpTimeoutMs, data, len, result, rh);
   if(rc == -1) return "";
   int n = ArraySize(result);
   if(n <= 0) return "";
   return CharArrayToString(result, 0, n, CP_UTF8);
}

string ReadStateFile()
{
   int h = FileOpen(InpStateFile, FILE_READ | FILE_BIN);
   if(h == INVALID_HANDLE) return "";
   int sz = (int)FileSize(h);
   if(sz <= 0) { FileClose(h); return ""; }
   char buf[];
   ArrayResize(buf, sz);
   int got = (int)FileReadArray(h, buf, 0, sz);
   FileClose(h);
   if(got <= 0) return "";
   return CharArrayToString(buf, 0, got, CP_UTF8);
}

bool WriteCmdFile(const string body)
{
   int h = FileOpen(InpCmdFile, FILE_WRITE | FILE_BIN);
   if(h == INVALID_HANDLE) return false;
   char data[];
   int len = StringToCharArray(body, data, 0, WHOLE_ARRAY, CP_UTF8);
   if(len > 0 && data[len - 1] == 0) len--;
   bool ok = false;
   if(len > 0) ok = (FileWriteArray(h, data, 0, len) > 0);
   FileClose(h);
   return ok;
}

void SendAction(const string actionName, const string extraJson = "")
{
   string body = "{\"action\":\"" + actionName + "\"";
   if(extraJson != "") body += "," + extraJson;
   body += "}";
   string resp = "";
   if(InpUseWebRequest)
      resp = HttpPostJson(InpBridgeUrl + "/action", body);
   if(resp == "" && InpUseFileFallback)
      WriteCmdFile(body);
   // Re-read the canonical state endpoint (works for HTTP & file IPC alike).
   g_poll_delay_ms = (uint)MathMax(250, InpPollSeconds * 1000);
   PollState();
}

void PollState()
{
   string js = "";
   bool got = false;
   bool viaHttp = false;
   if(InpUseWebRequest)
   {
      js = HttpGet(InpBridgeUrl + "/state");
      if(StringLen(js) > 0) { got = true; viaHttp = true; }
   }
   if(!got && InpUseFileFallback)
   {
      js = ReadStateFile();
      if(StringLen(js) > 0) got = true;
   }
   if(!got)
   {
      g_connected = false;
      g_parse_error = "";
      g_poll_delay_ms = 4000; // back off so an offline bridge never freezes the chart every second
      ResetState();
      g_st.valid = false;
      RedrawAll(true);
      return;
   }
   g_parse_error = "";
   if(!ParseState(js))
   {
      g_connected = false;
      g_parse_error = "onchart_state không đọc được (schema/JSON)";
      g_poll_delay_ms = 4000;
      ResetState();
      g_st.valid = false;
      RedrawAll(true);
      return;
   }
   g_connected = true;
   g_warned_net = false;
   g_poll_delay_ms = (uint)MathMax(250, InpPollSeconds * 1000);
   RedrawAll(true);
}

void HideAllOverlays()
{
   ObjectsDeleteAll(0, "AGIOC_OV_");
}

void CleanupAll()
{
   if(g_hud_on) { g_hud.Destroy(); g_hud_on = false; }
   if(g_panel_on) { g_panel.Destroy(); g_panel_on = false; }
   if(g_dlg_on) { g_dlg.Destroy(); g_dlg_on = false; }
   ObjectsDeleteAll(0, "AGIOC_");
}

//+------------------------------------------------------------------+
//| Button click routing                                             |
//+------------------------------------------------------------------+
void HandleButton(const string name)
{
   if(name == "AGIOC_BTN_COLLAPSE")
   {
      g_collapsed = !g_collapsed;
      if(g_collapsed && g_dlg_kind != 0) CloseDialog();
      g_need_redraw = true;
      RedrawAll(false);
      return;
   }
   if(name == "AGIOC_BTN_DLG_CANCEL")
   {
      CloseDialog();
      return;
   }
   if(name == "AGIOC_BTN_DLG_OK")
   {
      int kind = g_dlg_kind;
      if(kind == 1)
      {
         CloseDialog();
         SendAction("close_all", "\"confirm\":true");
      }
      else if(kind == 2)
      {
         OpenDialog(3);
      }
      else if(kind == 3)
      {
         CloseDialog();
         SendAction("set_mode", "\"mode\":\"LIVE\",\"confirm_token\":\"CONFIRM_LIVE\",\"double_confirm\":true");
      }
      else CloseDialog();
      return;
   }
   bool ok = g_connected && g_st.valid;
   if(name == "AGIOC_BTN_AUTO")
   {
      SendAction("toggle_auto");
   }
   else if(name == "AGIOC_BTN_COUNCIL")
   {
      SendAction("run_council");
   }
   else if(name == "AGIOC_BTN_MODE")
   {
      if(ok && g_st.mode == "LIVE")
         SendAction("set_mode", "\"mode\":\"PAPER\"");
      else
         OpenDialog(2);
   }
   else if(name == "AGIOC_BTN_PAUSE")
   {
      bool pauseNow = !(ok && (g_st.paused || g_st.kill_switch));
      SendAction("set_paused", pauseNow ? "\"value\":true" : "\"value\":false");
   }
   else if(name == "AGIOC_BTN_CLOSEALL")
   {
      if(ArraySize(g_positions) > 0) OpenDialog(1);
      else SendAction("close_all", "\"confirm\":true");
   }
   else if(name == "AGIOC_BTN_KILL")
   {
      bool turnOn = !(ok && g_st.kill_switch);
      SendAction("kill_switch", turnOn ? "\"value\":true" : "\"value\":false");
   }
}

//+------------------------------------------------------------------+
//| EA event handlers                                                |
//+------------------------------------------------------------------+
int OnInit()
{
   g_collapsed = InpStartCollapsed;
   g_dlg_kind = 0;
   g_connected = false;
   g_need_redraw = true;
   g_warned_net = false;
   g_parse_error = "";
   g_hud_on = false; g_panel_on = false; g_dlg_on = false;
   g_hud_w = 0; g_hud_h = 0; g_panel_w = 0; g_panel_h = 0; g_dlg_w = 0; g_dlg_h = 0;
   g_hud_x = -9999; g_hud_y = -9999; g_panel_x = -9999; g_panel_y = -9999; g_dlg_x = -9999; g_dlg_y = -9999;
   ApplyTheme();
   ObjectsDeleteAll(0, "AGIOC_");
   ResetState();
   if(InpHideOHLC)
   {
      g_prev_show_ohlc = ChartGetInteger(0, CHART_SHOW_OHLC);
      ChartSetInteger(0, CHART_SHOW_OHLC, false);
   }
   uint now = GetTickCount();
   g_last_poll_ms = now;
   g_next_poll_ms = now;
   g_poll_delay_ms = (uint)MathMax(250, InpPollSeconds * 1000);
   EventSetMillisecondTimer(300);
   PollState();
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   CleanupAll();
   if(InpHideOHLC)
      ChartSetInteger(0, CHART_SHOW_OHLC, (bool)g_prev_show_ohlc);
   ChartRedraw();
}

void OnTick()
{
   // The EA never trades. It only polls the companion bridge state.
   // Polling is driven by OnTimer so it keeps running without new ticks.
}

void OnTimer()
{
   uint now = GetTickCount();
   if(g_need_redraw)
   {
      g_need_redraw = false;
      RedrawAll(false);
   }
   if(now >= g_next_poll_ms)
   {
      g_next_poll_ms = now + g_poll_delay_ms;
      g_last_poll_ms = now;
      PollState();
   }
}

void OnChartEvent(const int id, const long &lparam, const double &dparam, const string &sparam)
{
   if(id == CHARTEVENT_OBJECT_CLICK)
   {
      if(StringFind(sparam, "AGIOC_BTN_") == 0)
      {
         ObjectSetInteger(0, sparam, OBJPROP_STATE, false);
         HandleButton(sparam);
         ChartRedraw();
      }
   }
   else if(id == CHARTEVENT_CHART_CHANGE)
   {
      g_need_redraw = true;
   }
}
//+------------------------------------------------------------------+
