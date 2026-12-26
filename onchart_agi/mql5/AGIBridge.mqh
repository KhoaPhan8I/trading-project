//+------------------------------------------------------------------+
//|                                                     AGIBridge.mqh|
//|  Localhost HTTP bridge client structs/helpers for OnChartAGI.mq5  |
//+------------------------------------------------------------------+
#property strict

#include "AGIJson.mqh"

struct AGITradeVerdict
  {
   bool     valid;
   string   id;
   string   action;
   string   side;
   string   regime;
   string   rationale;
   string   summary;
   double   entry;
   double   sl;
   double   tp;
   double   lot;
   double   risk_pct;
   double   rr;
   double   confidence;
   double   uncertainty;
   bool     abstain;
   bool     veto;
   string   veto_reason;
   double   votes_bull;
   double   votes_bear;
   double   votes_neutral;
   int      bull_count;
   int      bear_count;
   int      neutral_count;
   int      council_count;
   string   council_role[3];
   string   council_stance[3];
   string   council_rationale[3];
   double   council_conf[3];
   long     latency_ms;
   string   model_used;
   string   created_at;

   void     Reset()
     {
      valid=false; id=""; action=""; side=""; regime=""; rationale=""; summary="";
      entry=0; sl=0; tp=0; lot=0; risk_pct=0; rr=0; confidence=0; uncertainty=0;
      abstain=true; veto=false; veto_reason="";
      votes_bull=0; votes_bear=0; votes_neutral=0;
      bull_count=0; bear_count=0; neutral_count=0; council_count=0;
      for(int i=0;i<3;i++) { council_role[i]=""; council_stance[i]=""; council_rationale[i]=""; council_conf[i]=0; }
      latency_ms=0; model_used=""; created_at="";
     }
  };

struct AGIFeedItem
  {
   string   time;
   string   level;
   string   text;
  };

//+------------------------------------------------------------------+
//| Percent-encode a query parameter value                            |
//+------------------------------------------------------------------+
string AGIUrlEncode(const string s)
  {
   string out="";
   int len=StringLen(s);
   for(int i=0;i<len;i++)
     {
      ushort c=StringGetCharacter(s,i);
      if((c>='A' && c<='Z') || (c>='a' && c<='z') || (c>='0' && c<='9') || c=='-' || c=='_' || c=='.' || c=='~')
         out+=ShortToString(c);
      else if(c==' ')
         out+="%20";
      else
        {
         uchar b=(uchar)(c & 0xFF);
         out+="%"+StringFormat("%02X",b);
        }
     }
   return out;
  }

//+------------------------------------------------------------------+
//| Raw HTTP request through MT5 WebRequest (URL must be whitelisted) |
//+------------------------------------------------------------------+
bool AGIHttpRequest(const string method,const string url,const string body,const int timeout_ms,
                    string &out_text,string &out_headers,int &out_code)
  {
   char data[];
   int data_len=0;
   if(body!="")
     {
      data_len=StringToCharArray(body,data,0,WHOLE_ARRAY,CP_UTF8)-1;
      if(data_len<0)
         data_len=0;
     }
   else
      ArrayResize(data,0);
   char result[];
   string headers="";
   ResetLastError();
   out_code=WebRequest(method,url,"","",timeout_ms,data,data_len,result,headers);
   if(out_code==-1)
     {
      out_text="";
      out_headers="";
      return false;
     }
   out_text=CharArrayToString(result,0,WHOLE_ARRAY,CP_UTF8);
   out_headers=headers;
   return (out_code>=200 && out_code<300);
  }

//+------------------------------------------------------------------+
//| Parse a verdict object from a poll JSON ("decision" subtree)      |
//+------------------------------------------------------------------+
bool AGIParseVerdict(CAGIJson &js,const string prefix,AGITradeVerdict &v)
  {
   v.Reset();
   if(js.Find(prefix+"action")<0)
      return false;
   v.valid=true;
   v.id=js.GetString(prefix+"id");
   v.action=js.GetString(prefix+"action","WAIT");
   v.side=js.GetString(prefix+"side","NONE");
   v.regime=js.GetString(prefix+"regime","UNCERTAIN");
   v.rationale=js.GetString(prefix+"rationale");
   v.summary=js.GetString(prefix+"summary_vi");
   v.entry=js.GetDouble(prefix+"entry");
   v.sl=js.GetDouble(prefix+"sl");
   v.tp=js.GetDouble(prefix+"tp");
   v.lot=js.GetDouble(prefix+"lot");
   v.risk_pct=js.GetDouble(prefix+"risk_pct");
   v.rr=js.GetDouble(prefix+"risk.rr");
   v.confidence=js.GetDouble(prefix+"confidence");
   v.uncertainty=js.GetDouble(prefix+"uncertainty");
   v.abstain=js.GetBool(prefix+"abstain",true);
   v.veto=js.GetBool(prefix+"risk.veto",false);
   int rc=js.GetArraySize(prefix+"risk.veto_reasons");
   v.veto_reason="";
   for(int i=0;i<rc && i<3;i++)
     {
      string r=js.GetArrayString(prefix+"risk.veto_reasons",i,"");
      if(r!="")
        {
         if(v.veto_reason!="") v.veto_reason+="; ";
         v.veto_reason+=r;
        }
     }
   v.votes_bull=js.GetDouble(prefix+"votes.bull");
   v.votes_bear=js.GetDouble(prefix+"votes.bear");
   v.votes_neutral=js.GetDouble(prefix+"votes.neutral");
   v.bull_count=(int)js.GetLong(prefix+"votes.bull_count");
   v.bear_count=(int)js.GetLong(prefix+"votes.bear_count");
   v.neutral_count=(int)js.GetLong(prefix+"votes.neutral_count");
   v.council_count=js.GetArraySize(prefix+"council");
   if(v.council_count>3) v.council_count=3;
   for(int i=0;i<v.council_count;i++)
     {
      string base=prefix+"council."+IntegerToString(i)+".";
      v.council_role[i]=js.GetString(base+"role");
      v.council_stance[i]=js.GetString(base+"stance","NEUTRAL");
      v.council_rationale[i]=js.GetString(base+"rationale");
      v.council_conf[i]=js.GetDouble(base+"confidence");
     }
   v.latency_ms=js.GetLong(prefix+"latency_ms");
   v.model_used=js.GetString(prefix+"fcc.model_used");
   v.created_at=js.GetString(prefix+"created_at");
   return true;
  }
//+------------------------------------------------------------------+
