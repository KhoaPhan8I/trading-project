//+------------------------------------------------------------------+
//|                                                      AGIPanel.mqh|
//|  CCanvas premium on-chart control center for OnChartAGI.mq5       |
//+------------------------------------------------------------------+
#property strict

#include <Canvas\Canvas.mqh>
#include "AGIBridge.mqh"

#define AGI_PANEL_BASE_W   440
#define AGI_PANEL_HUD_H    88
#define AGI_PANEL_FEED_MAX 8

#define AGI_BTN_TOGGLE   "btn_toggle"
#define AGI_BTN_AUTO     "btn_auto"
#define AGI_BTN_CYCLE    "btn_cycle"
#define AGI_BTN_CLOSEALL "btn_closeall"
#define AGI_BTN_MODE     "btn_mode"

struct AGIPanelState
  {
   string   symbol;
   string   tf_label;
   string   mode_label;      // "AUTO · PAPER", "AUTO · LIVE", "PAUSED"
   bool     bridge_online;
   bool     fcc_healthy;
   bool     running;
   bool     auto_enabled;
   bool     live_mode;
   bool     collapsed;
   string   fcc_model;
   string   fcc_error;
   string   status_msg;
   string   paper_note;
   double   balance;
   double   equity;
   double   floating_pnl;
   double   daily_loss_pct;
   double   daily_loss_limit;
   double   risk_budget_used_pct;
   bool     has_verdict;
   AGITradeVerdict verdict;
   AGIFeedItem feed[AGI_PANEL_FEED_MAX];
   int      feed_count;
   double   eq_curve[240];
   int      eq_count;
   int      countdown_sec;
   string   confirm_btn;     // button short name currently awaiting confirmation
   double   price_bid;
   double   price_ask;
  };

class CAGIPanel
  {
private:
   CCanvas  m_canvas;
   string   m_prefix;
   string   m_canvas_name;
   string   m_font;
   int      m_x;
   int      m_y;
   double   m_scale;
   int      m_w;
   int      m_h;
   int      m_feed_lines;

   // ---- palette: self-contained dark premium card (readable on light & dark charts) ----
   uint     RGBA(const int r,const int g,const int b,const int a=255) const
     {
      return ((uint)a<<24)|((uint)r<<16)|((uint)g<<8)|(uint)b;
     }
   uint     C_BG()       const { return RGBA(14,20,32,240); }
   uint     C_BG2()      const { return RGBA(21,30,48,250); }
   uint     C_BORDER()   const { return RGBA(51,65,85,255); }
   uint     C_TRACK()    const { return RGBA(30,41,59,255); }
   uint     C_TEXT()     const { return RGBA(226,232,240,255); }
   uint     C_MUTED()    const { return RGBA(148,163,184,255); }
   uint     C_ACCENT()   const { return RGBA(56,189,248,255); }
   uint     C_BULL()     const { return RGBA(34,197,94,255); }
   uint     C_BEAR()     const { return RGBA(239,68,68,255); }
   uint     C_NEUTRAL()  const { return RGBA(245,158,11,255); }
   uint     C_WARN()     const { return RGBA(251,191,36,255); }
   uint     C_ORANGE()   const { return RGBA(249,115,22,255); }
   uint     C_BLUE()     const { return RGBA(59,130,246,255); }
   color    RGBc(const uint argb) const { return (color)(argb & 0x00FFFFFF); }

   int      S(const int v) const { return (int)MathRound(v*m_scale); }

   void     TextOut(const int x,const int y,const string txt,const uint clr,const double pt,
                    const uint align=TA_LEFT|TA_TOP,const uint weight=FW_NORMAL)
     {
      if(txt=="")
         return;
      m_canvas.FontSet(m_font,-(int)MathRound(pt*10.0*m_scale),weight);
      m_canvas.TextOut(x,y,txt,clr,align);
     }

   int      TextW(const string txt,const double pt,const uint weight=FW_NORMAL)
     {
      m_canvas.FontSet(m_font,-(int)MathRound(pt*10.0*m_scale),weight);
      return m_canvas.TextWidth(txt);
     }

   void     FillRoundRect(const int x1,const int y1,const int x2,const int y2,const int r,const uint clr)
     {
      if(x2<=x1 || y2<=y1)
         return;
      int rr=r;
      int maxr=(x2-x1)/2;
      int maxr2=(y2-y1)/2;
      if(rr>maxr) rr=maxr;
      if(rr>maxr2) rr=maxr2;
      if(rr<1)
        {
         m_canvas.FillRectangle(x1,y1,x2,y2,clr);
         return;
        }
      m_canvas.FillRectangle(x1+rr,y1,x2-rr,y2,clr);
      m_canvas.FillRectangle(x1,y1+rr,x2,y2-rr,clr);
      m_canvas.FillCircle(x1+rr,y1+rr,rr,clr);
      m_canvas.FillCircle(x2-rr,y1+rr,rr,clr);
      m_canvas.FillCircle(x1+rr,y2-rr,rr,clr);
      m_canvas.FillCircle(x2-rr,y2-rr,rr,clr);
     }

   void     DrawPanelBg(const int x1,const int y1,const int x2,const int y2,const int r,const uint fill,const uint border)
     {
      FillRoundRect(x1,y1,x2,y2,r,border);
      FillRoundRect(x1+1,y1+1,x2-1,y2-1,r-1,fill);
     }

   void     DrawBadge(const int x,const int y,const int w,const int h,const string txt,const uint bg,const double pt=8.5)
     {
      FillRoundRect(x,y,x+w,y+h,S(6),bg);
      TextOut(x+w/2,y+h/2,txt,C_TEXT(),pt,TA_CENTER|TA_VCENTER,FW_BOLD);
     }

   void     DrawBar(const int x,const int y,const int w,const int h,const double pct,const uint fill)
     {
      uint tr=C_TRACK();
      FillRoundRect(x,y,x+w,y+h,h/2,tr);
      int fw=(int)MathRound(w*MathMax(0.0,MathMin(1.0,pct)));
      if(fw>0)
        {
         if(fw<h) fw=h;
         FillRoundRect(x,y,x+fw,y+h,h/2,fill);
        }
     }

   string   FitText(const string txt,const double pt,const int max_px,const uint weight=FW_NORMAL)
     {
      m_canvas.FontSet(m_font,-(int)MathRound(pt*10.0*m_scale),weight);
      if(m_canvas.TextWidth(txt)<=max_px)
         return txt;
      int n=StringLen(txt);
      while(n>1)
        {
         n--;
         string t=StringSubstr(txt,0,n)+"…";
         if(m_canvas.TextWidth(t)<=max_px)
            return t;
        }
      return "";
     }

   void     WrapTwoLines(const string txt,const double pt,const int max_px,string &l1,string &l2)
     {
      l1="";
      l2="";
      string words[];
      int n=StringSplit(txt,32,words);
      if(n<=0)
         return;
      string cur="";
      bool first=true;
      for(int i=0;i<n;i++)
        {
         string cand=(cur=="") ? words[i] : cur+" "+words[i];
         if(TextW(cand,pt)<=max_px)
           {
            cur=cand;
            continue;
           }
         if(first)
           {
            l1=FitText(cand,pt,max_px);
            first=false;
            cur=words[i];
           }
         else
           {
            l2=FitText(cur,pt,max_px);
            return;
           }
        }
      if(first)
         l1=FitText(cur,pt,max_px);
      else
         l2=FitText(cur,pt,max_px);
     }

   // ---- HUD (always visible) ----
   void     DrawHud(AGIPanelState &st,const int W)
     {
      // brand (top-right reserved for the collapse/expand OBJ_BUTTON)
      TextOut(S(14),S(8),"◆ ON-CHART AGI",C_ACCENT(),10.5,TA_LEFT|TA_TOP,FW_BOLD);

      // row 2: symbol + TF + mode badge
      TextOut(S(14),S(28),st.symbol+" · "+st.tf_label,C_TEXT(),10.5,TA_LEFT|TA_TOP,FW_BOLD);
      uint mode_bg=C_WARN();
      if(st.auto_enabled)
         mode_bg=st.live_mode ? C_BEAR() : C_BULL();
      int bx=S(158);
      int bw=TextW(st.mode_label,8.3,FW_BOLD)+S(16);
      if(bw<S(96)) bw=S(96);
      if(bx+bw>W-S(14))
         bw=W-S(14)-bx;
      if(bw>S(40))
         DrawBadge(bx,S(26),bw,S(20),st.mode_label,mode_bg,8.3);

      // row 3: FCC status left, equity/PnL right
      int y3=S(50);
      uint dot_clr=st.fcc_healthy ? C_BULL() : C_BEAR();
      string fcc_txt=st.bridge_online ? (st.fcc_healthy ? "FCC LIVE" : "FCC OFFLINE") : "BRIDGE OFFLINE";
      m_canvas.FillCircle(S(18),y3+S(8),S(3),dot_clr);
      string model_short=st.fcc_model;
      int slash=StringFind(model_short,"/");
      if(slash>=0)
         model_short=StringSubstr(model_short,slash+1);
      if(StringLen(model_short)>18)
         model_short=StringSubstr(model_short,0,17)+"…";
      string left=fcc_txt+(model_short!="" ? " · "+model_short : "");
      TextOut(S(26),y3,left,st.fcc_healthy ? C_TEXT() : C_BEAR(),8.2,TA_LEFT|TA_TOP,FW_BOLD);

      string pnl_txt=StringFormat("Vốn %s · PnL %s%s",DoubleToString(st.equity,2),
                                  st.floating_pnl>=0 ? "+" : "",DoubleToString(st.floating_pnl,2));
      TextOut(W-S(12),y3+1,pnl_txt,C_MUTED(),7.8,TA_RIGHT|TA_TOP);

      // row 4: daily risk budget bar
      int y4=S(68);
      double limit=MathMax(0.01,st.daily_loss_limit);
      double used=MathMax(0.0,st.daily_loss_pct);
      double frac=used/limit;
      string rl=StringFormat("Rủi ro ngày: %.2f%% / %.1f%%",used,limit);
      TextOut(S(14),y4,rl,C_MUTED(),7.6,TA_LEFT|TA_TOP);
      int bar_x=S(168);
      int bar_w=W-S(14)-bar_x;
      if(bar_w>S(60))
        {
         uint bar_clr=C_BULL();
         if(frac>=0.99) bar_clr=C_BEAR();
         else if(frac>=0.6) bar_clr=C_WARN();
         DrawBar(bar_x,y4+S(2),bar_w,S(8),frac,bar_clr);
        }
      if(!st.bridge_online && st.status_msg!="")
         TextOut(W-S(104),S(8),FitText(st.status_msg,7.3,W-S(104)-S(124)),C_BEAR(),7.3,TA_RIGHT|TA_TOP);
     }

   // ---- expanded body ----
   void     DrawBody(AGIPanelState &st,const int W,const int H)
     {
      int y=S(132);
      uint div=C_BORDER();
      m_canvas.FillRectangle(S(12),S(126),W-S(12),S(127),div);

      // ================= COUNCIL SECTION =================
      TextOut(S(14),y,"HỘI ĐỒNG AGI",C_MUTED(),8.0,TA_LEFT|TA_TOP,FW_BOLD);
      string run_txt=st.running ? "● ĐANG PHÂN TÍCH..." : "● SẴN SÀNG";
      TextOut(W-S(14),y+1,run_txt,st.running ? C_ACCENT() : C_MUTED(),7.6,TA_RIGHT|TA_TOP);

      int votes_y=S(152);
      int label_x=S(14);
      int bar_x=S(92);
      int right_col_x=S(304);
      int bar_w=right_col_x-S(92)-S(48);
      if(bar_w<S(60)) bar_w=S(60);
      double bull=0,bear=0,neutral=0;
      int bc=0,ec=0,nc=0;
      if(st.has_verdict)
        {
         bull=st.verdict.votes_bull; bear=st.verdict.votes_bear; neutral=st.verdict.votes_neutral;
         bc=st.verdict.bull_count; ec=st.verdict.bear_count; nc=st.verdict.neutral_count;
        }
      TextOut(label_x,votes_y,"▲ TĂNG",C_BULL(),8.3,TA_LEFT|TA_TOP,FW_BOLD);
      DrawBar(bar_x,votes_y+S(3),bar_w,S(10),bull,C_BULL());
      TextOut(bar_x+bar_w+S(7),votes_y,StringFormat("%d%% (%d)",(int)MathRound(bull*100),bc),C_TEXT(),8.0);

      int yb=votes_y+S(24);
      TextOut(label_x,yb,"▼ GIẢM",C_BEAR(),8.3,TA_LEFT|TA_TOP,FW_BOLD);
      DrawBar(bar_x,yb+S(3),bar_w,S(10),bear,C_BEAR());
      TextOut(bar_x+bar_w+S(7),yb,StringFormat("%d%% (%d)",(int)MathRound(bear*100),ec),C_TEXT(),8.0);

      int yn=votes_y+S(48);
      TextOut(label_x,yn,"● TRUNG LẬP",C_NEUTRAL(),8.0,TA_LEFT|TA_TOP,FW_BOLD);
      DrawBar(bar_x,yn+S(3),bar_w,S(10),neutral,C_NEUTRAL());
      TextOut(bar_x+bar_w+S(7),yn,StringFormat("%d%% (%d)",(int)MathRound(neutral*100),nc),C_TEXT(),8.0);

      // right column: regime + confidence gauge
      string regime="—";
      double conf=0,unc=0;
      if(st.has_verdict)
        {
         regime=st.verdict.regime;
         conf=st.verdict.confidence;
         unc=st.verdict.uncertainty;
        }
      int rc_x=right_col_x;
      int rc_w=W-S(14)-rc_x;
      TextOut(rc_x,votes_y,"CHẾ ĐỘ",C_MUTED(),7.2,TA_LEFT|TA_TOP,FW_BOLD);
      string regime_vi=regime;
      if(regime=="TREND_UP") regime_vi="TĂNG";
      else if(regime=="TREND_DOWN") regime_vi="GIẢM";
      else if(regime=="RANGE") regime_vi="ĐI NGANG";
      else if(regime=="VOLATILE") regime_vi="BIẾN ĐỘNG";
      else if(regime=="UNCERTAIN") regime_vi="BẤT ĐỊNH";
      uint reg_clr=C_MUTED();
      if(regime=="TREND_UP") reg_clr=C_BULL();
      else if(regime=="TREND_DOWN") reg_clr=C_BEAR();
      else if(regime=="VOLATILE" || regime=="UNCERTAIN") reg_clr=C_WARN();
      TextOut(rc_x,votes_y+S(13),FitText(regime_vi,9.5,rc_w,FW_BOLD),reg_clr,9.5,TA_LEFT|TA_TOP,FW_BOLD);

      int gy=votes_y+S(38);
      TextOut(rc_x,gy,"TIN CẬY",C_MUTED(),7.2,TA_LEFT|TA_TOP,FW_BOLD);
      TextOut(W-S(14),gy-2,StringFormat("%d%%",(int)MathRound(conf*100)),
             conf>=0.6 ? C_BULL() : (conf>=0.4 ? C_WARN() : C_BEAR()),9.5,TA_RIGHT|TA_TOP,FW_BOLD);
      int segs=12;
      int seg_gap=S(2);
      int seg_w=(rc_w-seg_gap*(segs-1))/segs;
      if(seg_w<S(2)) seg_w=S(2);
      int gy2=gy+S(14);
      uint gfill=conf>=0.6 ? C_BULL() : (conf>=0.4 ? C_WARN() : C_BEAR());
      int filled=(int)MathRound(conf*segs);
      for(int i=0;i<segs;i++)
        {
         int sx=rc_x+i*(seg_w+seg_gap);
         FillRoundRect(sx,gy2,sx+seg_w,gy2+S(6),S(2),i<filled ? gfill : C_TRACK());
        }
      TextOut(rc_x,gy2+S(11),StringFormat("Bất định %d%%",(int)MathRound(unc*100)),
              unc>0.6 ? C_WARN() : C_MUTED(),7.2);

      // ================= ACTION SECTION =================
      int ay=S(240);
      m_canvas.FillRectangle(S(12),ay-S(10),W-S(12),ay-S(9),div);
      string action="WAIT";
      if(st.has_verdict)
         action=st.verdict.action;
      uint act_clr=C_NEUTRAL();
      string act_icon="●";
      string act_label="CHỜ";
      if(action=="BUY") { act_clr=C_BULL(); act_icon="▲"; act_label="MUA"; }
      else if(action=="SELL") { act_clr=C_BEAR(); act_icon="▼"; act_label="BÁN"; }
      else if(action=="HOLD") { act_clr=C_BLUE(); act_icon="◆"; act_label="GIỮ"; }
      else if(action=="CLOSE") { act_clr=C_ORANGE(); act_icon="✕"; act_label="ĐÓNG"; }
      else if(action=="WAIT") { act_clr=C_NEUTRAL(); act_icon="●"; act_label="CHỜ"; }

      int badge_w=S(128);
      int badge_h=S(46);
      FillRoundRect(S(14),ay,S(14)+badge_w,ay+badge_h,S(8),act_clr);
      TextOut(S(14)+badge_w/2,ay+S(12),act_icon+" "+action,C_BG(),15.0,TA_CENTER|TA_VCENTER,FW_BOLD);
      TextOut(S(14)+badge_w/2,ay+badge_h-S(10),act_label,C_TEXT(),7.4,TA_CENTER|TA_VCENTER,FW_BOLD);

      int ix=S(14)+badge_w+S(12);
      int iw=W-S(14)-ix;
      if(st.has_verdict && (action=="BUY" || action=="SELL"))
        {
         TextOut(ix,ay+1,StringFormat("Entry %s · SL %s",DoubleToString(st.verdict.entry,2),DoubleToString(st.verdict.sl,2)),
                 C_TEXT(),8.6,TA_LEFT|TA_TOP,FW_BOLD);
         TextOut(ix,ay+S(16),StringFormat("TP %s · Lot %s",DoubleToString(st.verdict.tp,2),
                                          DoubleToString(st.verdict.lot,2)),C_TEXT(),8.6,TA_LEFT|TA_TOP,FW_BOLD);
         TextOut(ix,ay+S(31),StringFormat("Rủi ro %.2f%% · RR %.1f",st.verdict.risk_pct,st.verdict.rr),C_MUTED(),7.8);
        }
      else if(st.has_verdict)
        {
         TextOut(ix,ay+2,FitText(st.verdict.summary,8.2,iw),C_TEXT(),8.2,TA_LEFT|TA_TOP,FW_BOLD);
         if(st.paper_note!="")
            TextOut(ix,ay+S(20),FitText(st.paper_note,7.8,iw),C_MUTED(),7.8);
         else if(st.verdict.sl>0 || st.verdict.tp>0)
            TextOut(ix,ay+S(20),FitText("SL "+DoubleToString(st.verdict.sl,2)+" · TP "+DoubleToString(st.verdict.tp,2),7.8,iw),C_MUTED(),7.8);
        }
      else
        {
         TextOut(ix,ay+6,"Chưa có quyết định — nhấn CHẠY COUNCIL",C_MUTED(),8.2);
         TextOut(ix,ay+S(22),FitText(st.status_msg,7.6,iw),C_MUTED(),7.6);
        }

      // risk status line
      int ry=ay+badge_h+S(6);
      string risk_txt="✓ RISK OK — trong giới hạn";
      uint risk_clr=C_BULL();
      if(st.has_verdict && st.verdict.veto)
        {
         risk_clr=C_BEAR();
         risk_txt="✕ VETO: "+(st.verdict.veto_reason!="" ? st.verdict.veto_reason : "Risk Manager từ chối");
        }
      else if(st.has_verdict && st.verdict.abstain)
        {
         risk_clr=C_WARN();
         risk_txt="⚠ ABSTAIN — hội đồng chưa đủ tự tin";
        }
      TextOut(S(14),ry,FitText(risk_txt,7.8,W-S(28),FW_BOLD),risk_clr,7.8,TA_LEFT|TA_TOP,FW_BOLD);

      // rationale (2 lines)
      string l1="",l2="";
      string rtxt=st.has_verdict ? st.verdict.rationale : "Hệ thống tự phân tích khi có nến đóng mới hoặc theo chu kỳ.";
      WrapTwoLines(rtxt,7.9,W-S(28),l1,l2);
      int r1y=ry+S(15);
      TextOut(S(14),r1y,l1,C_TEXT(),7.9);
      TextOut(S(14),r1y+S(13),l2,C_TEXT(),7.9);

      // ================= EQUITY SPARKLINE + COUNTDOWN =================
      int sy=r1y+S(37);
      m_canvas.FillRectangle(S(12),sy-S(10),W-S(12),sy-S(9),div);
      TextOut(S(14),sy,"ĐƯỜNG VỐN",C_MUTED(),7.8,TA_LEFT|TA_TOP,FW_BOLD);
      string cd_txt=st.running ? "ĐANG PHÂN TÍCH..." :
                    StringFormat("Chu kỳ sau: %02d:%02d",st.countdown_sec/60,st.countdown_sec%60);
      TextOut(W-S(14),sy,cd_txt,st.running ? C_ACCENT() : C_TEXT(),7.9,TA_RIGHT|TA_TOP,FW_BOLD);

      int sp_x1=S(14);
      int sp_x2=W-S(14);
      int sp_y1=sy+S(16);
      int sp_y2=sp_y1+S(44);
      FillRoundRect(sp_x1,sp_y1,sp_x2,sp_y2,S(5),C_BG2());
      if(st.eq_count>=2)
        {
         double mn=st.eq_curve[0],mx=st.eq_curve[0];
         for(int i=1;i<st.eq_count;i++)
           {
            if(st.eq_curve[i]<mn) mn=st.eq_curve[i];
            if(st.eq_curve[i]>mx) mx=st.eq_curve[i];
           }
         double rng=mx-mn;
         if(rng<=0) rng=1.0;
         int n=st.eq_count;
         int span=sp_x2-sp_x1-S(8);
         int base_y=sp_y2-S(4);
         int plot_h=sp_y2-sp_y1-S(10);
         uint fill_clr=RGBA(56,189,248,36);
         int prev_x=-1;
         int prev_y=base_y;
         int xs[],ys[];
         ArrayResize(xs,n);
         ArrayResize(ys,n);
         for(int i=0;i<n;i++)
           {
            int px=sp_x1+S(4)+(int)MathRound((double)i/(double)(n-1)*span);
            int py=base_y-(int)MathRound((st.eq_curve[i]-mn)/rng*plot_h);
            xs[i]=px;
            ys[i]=py;
            if(prev_x>=0 && px>prev_x)
              {
               int steps=px-prev_x;
               for(int kx=0;kx<steps;kx++)
                 {
                  double t=(double)kx/(double)steps;
                  int yy=(int)MathRound(prev_y+(py-prev_y)*t);
                  m_canvas.LineVertical(prev_x+kx,yy,base_y,fill_clr);
                 }
              }
            prev_x=px;
            prev_y=py;
           }
         m_canvas.PolylineAA(xs,ys,C_ACCENT());
         string eq_lbl=StringFormat("%s → %s",DoubleToString(mn,2),DoubleToString(mx,2));
         TextOut(sp_x2-S(6),sp_y1+S(3),eq_lbl,C_MUTED(),6.8,TA_RIGHT|TA_TOP);
        }
      else
        {
         TextOut((sp_x1+sp_x2)/2,(sp_y1+sp_y2)/2,"Chưa đủ dữ liệu đường vốn",C_MUTED(),7.6,TA_CENTER|TA_VCENTER);
        }

      // ================= EVENT LOG =================
      int ly=sp_y2+S(15);
      m_canvas.FillRectangle(S(12),ly-S(10),W-S(12),ly-S(9),div);
      TextOut(S(14),ly,"NHẬT KÝ SỰ KIỆN",C_MUTED(),7.8,TA_LEFT|TA_TOP,FW_BOLD);
      int lines=MathMin(m_feed_lines,st.feed_count);
      int fy=ly+S(15);
      for(int i=0;i<lines;i++)
        {
         int idx=st.feed_count-1-i; // newest first
         if(idx<0)
            break;
         uint lv=C_TEXT();
         string lvl=st.feed[idx].level;
         if(lvl=="error") lv=C_BEAR();
         else if(lvl=="warn") lv=C_WARN();
         else if(lvl=="outcome") lv=C_ACCENT();
         string line="["+st.feed[idx].time+"] "+st.feed[idx].text;
         TextOut(S(14),fy+i*S(15),FitText(line,7.6,W-S(28)),lv,7.6);
        }
     }

   void     ApplyCanvasProps()
     {
      ObjectSetInteger(0,m_canvas_name,OBJPROP_CORNER,CORNER_LEFT_UPPER);
      ObjectSetInteger(0,m_canvas_name,OBJPROP_BACK,false);
      ObjectSetInteger(0,m_canvas_name,OBJPROP_SELECTABLE,false);
      ObjectSetInteger(0,m_canvas_name,OBJPROP_SELECTED,false);
      ObjectSetInteger(0,m_canvas_name,OBJPROP_HIDDEN,true);
      ObjectSetInteger(0,m_canvas_name,OBJPROP_ZORDER,100);
      ObjectSetInteger(0,m_canvas_name,OBJPROP_XDISTANCE,m_x);
      ObjectSetInteger(0,m_canvas_name,OBJPROP_YDISTANCE,m_y);
     }

   void     EnsureSize(const int w,const int h)
     {
      if(w==m_w && h==m_h)
         return;
      if(m_canvas.Resize(w,h))
        {
         m_w=w;
         m_h=h;
         ApplyCanvasProps();
        }
     }

   void     MakeButton(const string short_name,const int x,const int y,const int w,const int h,
                       const string label,const uint argb_bg,const uint argb_fg)
     {
      if(w<=0 || h<=0)
         return;
      string name=m_prefix+short_name;
      if(ObjectFind(0,name)<0)
        {
         if(!ObjectCreate(0,name,OBJ_BUTTON,0,0,0))
            return;
         ObjectSetInteger(0,name,OBJPROP_CORNER,CORNER_LEFT_UPPER);
         ObjectSetInteger(0,name,OBJPROP_SELECTABLE,false);
         ObjectSetInteger(0,name,OBJPROP_HIDDEN,true);
         ObjectSetInteger(0,name,OBJPROP_ZORDER,101);
         ObjectSetString(0,name,OBJPROP_FONT,m_font);
         ObjectSetInteger(0,name,OBJPROP_TIMEFRAMES,OBJ_ALL_PERIODS);
         ObjectSetString(0,name,OBJPROP_TOOLTIP,"ON-CHART AGI");
         ObjectSetInteger(0,name,OBJPROP_BACK,false);
        }
      ObjectSetInteger(0,name,OBJPROP_XDISTANCE,x);
      ObjectSetInteger(0,name,OBJPROP_YDISTANCE,y);
      ObjectSetInteger(0,name,OBJPROP_XSIZE,w);
      ObjectSetInteger(0,name,OBJPROP_YSIZE,h);
      ObjectSetInteger(0,name,OBJPROP_BGCOLOR,RGBc(argb_bg));
      ObjectSetInteger(0,name,OBJPROP_COLOR,RGBc(argb_fg));
      ObjectSetInteger(0,name,OBJPROP_BORDER_COLOR,RGBc(C_BORDER()));
      ObjectSetInteger(0,name,OBJPROP_FONTSIZE,(int)MathMax(6,MathRound(7.8*m_scale)));
      ObjectSetInteger(0,name,OBJPROP_STATE,false);
      ObjectSetString(0,name,OBJPROP_TEXT,label);
     }

   void     PlaceButtons(AGIPanelState &st,const int W)
     {
      int tb_w=S(82);
      int tb_h=S(22);
      string t_label=st.collapsed ? "MỞ RỘNG ▾" : "THU GỌN ▴";
      MakeButton(AGI_BTN_TOGGLE,m_x+W-tb_w-S(10),m_y+S(8),tb_w,tb_h,t_label,C_TRACK(),C_TEXT());
      if(st.collapsed)
        {
         string names[4]={AGI_BTN_AUTO,AGI_BTN_CYCLE,AGI_BTN_CLOSEALL,AGI_BTN_MODE};
         for(int i=0;i<4;i++)
            ObjectDelete(0,m_prefix+names[i]);
         return;
        }
      int pad=S(10);
      int gap=S(4);
      int by=m_y+S(92);
      int bh=S(27);
      int total_w=W-pad*2-gap*3;
      int w1=(int)MathRound(total_w*(98.0/408.0));
      int w2=(int)MathRound(total_w*(128.0/408.0));
      int w3=(int)MathRound(total_w*(98.0/408.0));
      int w4=total_w-w1-w2-w3;
      int x1=m_x+pad;
      int x2=x1+w1+gap;
      int x3=x2+w2+gap;
      int x4=x3+w3+gap;

      string auto_lbl=st.auto_enabled ? "■ TẮT AUTO" : "▶ BẬT AUTO";
      uint auto_bg=st.auto_enabled ? (st.live_mode ? C_BEAR() : C_BULL()) : C_TRACK();
      uint auto_fg=st.auto_enabled ? C_BG() : C_TEXT();
      MakeButton(AGI_BTN_AUTO,x1,by,w1,bh,auto_lbl,auto_bg,auto_fg);

      uint cyc_bg=st.running ? C_TRACK() : RGBA(37,99,235,255);
      MakeButton(AGI_BTN_CYCLE,x2,by,w2,bh,st.running ? "… ĐANG CHẠY" : "CHẠY COUNCIL",cyc_bg,C_TEXT());

      bool confirm_close=(st.confirm_btn==AGI_BTN_CLOSEALL);
      MakeButton(AGI_BTN_CLOSEALL,x3,by,w3,bh,confirm_close ? "XÁC NHẬN?" : "ĐÓNG TẤT CẢ",
                 confirm_close ? C_BEAR() : RGBA(127,29,29,255),C_TEXT());

      bool confirm_mode=(st.confirm_btn==AGI_BTN_MODE);
      string mode_btn=st.live_mode ? "PAPER" : "LIVE";
      if(confirm_mode)
         mode_btn="CHẮC CHẮN?";
      uint mode_bg=C_TRACK();
      if(st.live_mode) mode_bg=C_BEAR();
      if(confirm_mode) mode_bg=C_WARN();
      MakeButton(AGI_BTN_MODE,x4,by,w4,bh,mode_btn,mode_bg,C_TEXT());
     }

public:
            CAGIPanel() { m_x=16; m_y=24; m_scale=1.0; m_w=0; m_h=0; m_feed_lines=5; m_font="Segoe UI"; }
           ~CAGIPanel() {}

   bool     Create(const string prefix,const int px,const int py,const double scale,
                   const string font_name="Segoe UI")
     {
      m_prefix=prefix;
      m_canvas_name=prefix+"canvas";
      m_x=px;
      m_y=py;
      m_scale=scale;
      if(m_scale<0.8) m_scale=0.8;
      if(m_scale>2.0) m_scale=2.0;
      m_font=font_name;
      m_w=0;
      m_h=0;
      int w=S(AGI_PANEL_BASE_W);
      int h=S(AGI_PANEL_HUD_H);
      if(!m_canvas.CreateBitmapLabel(m_canvas_name,m_x,m_y,w,h,COLOR_FORMAT_ARGB_NORMALIZE))
         return false;
      m_w=w;
      m_h=h;
      ApplyCanvasProps();
      return true;
     }

   void     Destroy()
     {
      m_canvas.Destroy();
     }

   string   Prefix() const { return m_prefix; }
   string   CanvasName() const { return m_canvas_name; }

   int      PanelW(const int chart_w) const
     {
      int base=S(AGI_PANEL_BASE_W);
      int avail=chart_w-m_x-S(10);
      if(avail<base)
         base=(int)MathMax(S(320),avail);
      return base;
     }

   void     Render(AGIPanelState &st,const int chart_w,const int chart_h)
     {
      int W=PanelW(chart_w);
      int max_lines=AGI_PANEL_FEED_MAX;
      int fixed_bottom=S(448);
      int avail=chart_h-m_y-fixed_bottom;
      int line_h=S(15);
      int feed_lines=(line_h>0) ? (avail/line_h) : 4;
      if(feed_lines>max_lines) feed_lines=max_lines;
      if(feed_lines<2) feed_lines=2;
      m_feed_lines=feed_lines;
      int H=st.collapsed ? S(AGI_PANEL_HUD_H) : S(440)+feed_lines*line_h+S(8);
      if(H>chart_h-m_y-S(6))
         H=(int)MathMax(S(AGI_PANEL_HUD_H),chart_h-m_y-S(6));
      m_canvas.Erase(RGBA(0,0,0,0));
      EnsureSize(W,H);
      DrawPanelBg(0,0,W-1,H-1,S(12),C_BG(),C_BORDER());
      // HUD band slightly lighter
      FillRoundRect(S(1),S(1),W-S(2),S(AGI_PANEL_HUD_H)-S(1),S(11),C_BG2());
      m_canvas.FillRectangle(S(1),S(AGI_PANEL_HUD_H)-S(14),W-S(2),S(AGI_PANEL_HUD_H)-S(2),C_BG2());
      DrawHud(st,W);
      if(!st.collapsed)
         DrawBody(st,W,H);
      m_canvas.Update(true);
      PlaceButtons(st,W);
     }
  };
//+------------------------------------------------------------------+
