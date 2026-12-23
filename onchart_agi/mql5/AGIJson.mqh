//+------------------------------------------------------------------+
//|                                                       AGIJson.mqh|
//|  Minimal dependency-free JSON parser for OnChartAGI.mq5           |
//|  Supports objects, arrays, strings (UTF-8 + \uXXXX), numbers,     |
//|  booleans, null. Path access: "a.b.0.c" (object keys / indexes).  |
//+------------------------------------------------------------------+
#property strict

#define AGI_J_NULL   0
#define AGI_J_BOOL   1
#define AGI_J_NUM    2
#define AGI_J_STR    3
#define AGI_J_ARR    4
#define AGI_J_OBJ    5

class CAGIJson
  {
private:
   int      m_type[];
   string   m_key[];
   string   m_sval[];
   double   m_num[];
   bool     m_bval[];
   int      m_child[];
   int      m_next[];
   int      m_count;
   int      m_root;
   string   m_src;
   int      m_pos;
   int      m_len;
   string   m_err;

   int      NewNode(const int type, const string key)
     {
      int idx = m_count;
      m_count++;
      ArrayResize(m_type, m_count);
      ArrayResize(m_key, m_count);
      ArrayResize(m_sval, m_count);
      ArrayResize(m_num, m_count);
      ArrayResize(m_bval, m_count);
      ArrayResize(m_child, m_count);
      ArrayResize(m_next, m_count);
      m_type[idx] = type;
      m_key[idx] = key;
      m_sval[idx] = "";
      m_num[idx] = 0.0;
      m_bval[idx] = false;
      m_child[idx] = -1;
      m_next[idx] = -1;
      return idx;
     }

   ushort   Cur()
     {
      if(m_pos >= m_len)
         return 0;
      return StringGetCharacter(m_src, m_pos);
     }

   void     SkipWS()
     {
      while(m_pos < m_len)
        {
         ushort c = StringGetCharacter(m_src, m_pos);
         if(c == ' ' || c == '\t' || c == '\r' || c == '\n')
            m_pos++;
         else
            break;
        }
     }

   int      HexVal(const ushort c)
     {
      if(c >= '0' && c <= '9')
         return (int)(c - '0');
      if(c >= 'a' && c <= 'f')
         return (int)(c - 'a' + 10);
      if(c >= 'A' && c <= 'F')
         return (int)(c - 'A' + 10);
      return -1;
     }

   string   ParseString()
     {
      // assumes m_pos is at opening quote
      m_pos++;
      string out = "";
      while(m_pos < m_len)
        {
         ushort c = StringGetCharacter(m_src, m_pos);
         m_pos++;
         if(c == '"')
            return out;
         if(c == '\\')
           {
            if(m_pos >= m_len)
               break;
            ushort e = StringGetCharacter(m_src, m_pos);
            m_pos++;
            if(e == '"') out += "\"";
            else if(e == '\\') out += "\\";
            else if(e == '/') out += "/";
            else if(e == 'b') out += ShortToString((ushort)8);
            else if(e == 'f') out += ShortToString((ushort)12);
            else if(e == 'n') out += "\n";
            else if(e == 'r') out += "\r";
            else if(e == 't') out += "\t";
            else if(e == 'u')
              {
               int code = 0;
               for(int k = 0; k < 4 && m_pos < m_len; k++)
                 {
                  int hv = HexVal(StringGetCharacter(m_src, m_pos));
                  m_pos++;
                  if(hv < 0)
                    {
                     m_err = "bad \\u escape";
                     return out;
                    }
                  code = code * 16 + hv;
                 }
               if(code > 0)
                  out += ShortToString((ushort)code);
              }
            else
               out += ShortToString(e);
           }
         else
            out += ShortToString(c);
        }
      m_err = "unterminated string";
      return out;
     }

   int      ParseValue(const string key)
     {
      SkipWS();
      if(m_pos >= m_len)
        {
         m_err = "unexpected end";
         return -1;
        }
      ushort c = Cur();
      if(c == '{')
        {
         m_pos++;
         int node = NewNode(AGI_J_OBJ, key);
         int first = -1;
         int last = -1;
         SkipWS();
         if(Cur() == '}')
           {
            m_pos++;
            return node;
           }
         while(m_pos < m_len)
           {
            SkipWS();
            if(Cur() != '"')
              {
               m_err = "expected object key";
               return -1;
              }
            string k = ParseString();
            if(m_err != "")
               return -1;
            SkipWS();
            if(Cur() != ':')
              {
               m_err = "expected ':'";
               return -1;
              }
            m_pos++;
            int child = ParseValue(k);
            if(child < 0)
               return -1;
            if(first < 0)
               first = child;
            else
               m_next[last] = child;
            last = child;
            SkipWS();
            ushort sep = Cur();
            if(sep == ',')
              {
               m_pos++;
               continue;
              }
            if(sep == '}')
              {
               m_pos++;
               break;
              }
            m_err = "expected , or }";
            return -1;
           }
         m_child[node] = first;
         return node;
        }
      if(c == '[')
        {
         m_pos++;
         int node = NewNode(AGI_J_ARR, key);
         int first = -1;
         int last = -1;
         SkipWS();
         if(Cur() == ']')
           {
            m_pos++;
            return node;
           }
         while(m_pos < m_len)
           {
            int child = ParseValue("");
            if(child < 0)
               return -1;
            if(first < 0)
               first = child;
            else
               m_next[last] = child;
            last = child;
            SkipWS();
            ushort sep = Cur();
            if(sep == ',')
              {
               m_pos++;
               continue;
              }
            if(sep == ']')
              {
               m_pos++;
               break;
              }
            m_err = "expected , or ]";
            return -1;
           }
         m_child[node] = first;
         return node;
        }
      if(c == '"')
        {
         int node = NewNode(AGI_J_STR, key);
         m_sval[node] = ParseString();
         if(m_err != "")
            return -1;
         return node;
        }
      if(c == 't')
        {
         if(StringSubstr(m_src, m_pos, 4) == "true")
           {
            m_pos += 4;
            int node = NewNode(AGI_J_BOOL, key);
            m_bval[node] = true;
            return node;
           }
         m_err = "bad literal";
         return -1;
        }
      if(c == 'f')
        {
         if(StringSubstr(m_src, m_pos, 5) == "false")
           {
            m_pos += 5;
            int node = NewNode(AGI_J_BOOL, key);
            m_bval[node] = false;
            return node;
           }
         m_err = "bad literal";
         return -1;
        }
      if(c == 'n')
        {
         if(StringSubstr(m_src, m_pos, 4) == "null")
           {
            m_pos += 4;
            return NewNode(AGI_J_NULL, key);
           }
         m_err = "bad literal";
         return -1;
        }
      // number
      int start = m_pos;
      while(m_pos < m_len)
        {
         ushort ch = Cur();
         if((ch >= '0' && ch <= '9') || ch == '-' || ch == '+' || ch == '.' || ch == 'e' || ch == 'E')
            m_pos++;
         else
            break;
        }
      if(m_pos == start)
        {
         m_err = "unexpected char";
         return -1;
        }
      string num_s = StringSubstr(m_src, start, m_pos - start);
      int node = NewNode(AGI_J_NUM, key);
      m_num[node] = StringToDouble(num_s);
      return node;
     }

   int      ChildByKey(const int node, const string key)
     {
      if(node < 0 || m_type[node] != AGI_J_OBJ)
         return -1;
      int c = m_child[node];
      while(c >= 0)
        {
         if(m_key[c] == key)
            return c;
         c = m_next[c];
        }
      return -1;
     }

   int      ChildByIdx(const int node, const int idx)
     {
      if(node < 0 || m_type[node] != AGI_J_ARR || idx < 0)
         return -1;
      int c = m_child[node];
      int i = 0;
      while(c >= 0)
        {
         if(i == idx)
            return c;
         c = m_next[c];
         i++;
        }
      return -1;
     }

public:
            CAGIJson() { m_count = 0; m_root = -1; m_err = ""; m_pos = 0; m_len = 0; }
           ~CAGIJson() {}

   bool     Parse(const string src)
     {
      m_src = src;
      m_len = StringLen(m_src);
      m_pos = 0;
      m_count = 0;
      m_root = -1;
      m_err = "";
      ArrayResize(m_type, 0);
      ArrayResize(m_key, 0);
      ArrayResize(m_sval, 0);
      ArrayResize(m_num, 0);
      ArrayResize(m_bval, 0);
      ArrayResize(m_child, 0);
      ArrayResize(m_next, 0);
      SkipWS();
      if(m_pos >= m_len)
        {
         m_err = "empty json";
         return false;
        }
      m_root = ParseValue("");
      if(m_root < 0 || m_err != "")
         return false;
      return true;
     }

   string   Error() const { return m_err; }
   bool     IsEmpty() const { return m_root < 0; }

   int      Find(const string path)
     {
      if(m_root < 0)
         return -1;
      if(path == "" || path == "$")
         return m_root;
      string parts[];
      int n = StringSplit(path, '.', parts);
      int node = m_root;
      for(int i = 0; i < n; i++)
        {
         string tok = parts[i];
         if(m_type[node] == AGI_J_OBJ)
           {
            node = ChildByKey(node, tok);
            if(node < 0)
               return -1;
           }
         else if(m_type[node] == AGI_J_ARR)
           {
            int idx = (int)StringToInteger(tok);
            node = ChildByIdx(node, idx);
            if(node < 0)
               return -1;
           }
         else
            return -1;
        }
      return node;
     }

   int      TypeOf(const string path)
     {
      int n = Find(path);
      return (n < 0) ? -1 : m_type[n];
     }

   string   GetString(const string path, const string def = "")
     {
      int n = Find(path);
      if(n < 0)
         return def;
      if(m_type[n] == AGI_J_STR)
         return m_sval[n];
      if(m_type[n] == AGI_J_NUM)
         return DoubleToString(m_num[n], 8);
      if(m_type[n] == AGI_J_BOOL)
         return m_bval[n] ? "true" : "false";
      return def;
     }

   double   GetDouble(const string path, const double def = 0.0)
     {
      int n = Find(path);
      if(n < 0)
         return def;
      if(m_type[n] == AGI_J_NUM)
         return m_num[n];
      if(m_type[n] == AGI_J_STR)
         return StringToDouble(m_sval[n]);
      if(m_type[n] == AGI_J_BOOL)
         return m_bval[n] ? 1.0 : 0.0;
      return def;
     }

   long     GetLong(const string path, const long def = 0)
     {
      int n = Find(path);
      if(n < 0)
         return def;
      if(m_type[n] == AGI_J_NUM)
         return (long)MathRound(m_num[n]);
      if(m_type[n] == AGI_J_STR)
         return StringToInteger(m_sval[n]);
      return def;
     }

   bool     GetBool(const string path, const bool def = false)
     {
      int n = Find(path);
      if(n < 0)
         return def;
      if(m_type[n] == AGI_J_BOOL)
         return m_bval[n];
      if(m_type[n] == AGI_J_NUM)
         return (m_num[n] != 0.0);
      if(m_type[n] == AGI_J_STR)
         return (m_sval[n] == "true" || m_sval[n] == "1");
      return def;
     }

   int      GetArraySize(const string path)
     {
      int n = Find(path);
      if(n < 0 || m_type[n] != AGI_J_ARR)
         return 0;
      int cnt = 0;
      int c = m_child[n];
      while(c >= 0)
        {
         cnt++;
         c = m_next[c];
        }
      return cnt;
     }

   string   GetArrayString(const string path, const int idx, const string key, const string def = "")
     {
      int arr = Find(path);
      int elem = ChildByIdx(arr, idx);
      if(elem < 0)
         return def;
      if(key == "")
         return (m_type[elem] == AGI_J_STR) ? m_sval[elem] : def;
      int c = ChildByKey(elem, key);
      if(c < 0)
         return def;
      if(m_type[c] == AGI_J_STR)
         return m_sval[c];
      if(m_type[c] == AGI_J_NUM)
         return DoubleToString(m_num[c], 8);
      if(m_type[c] == AGI_J_BOOL)
         return m_bval[c] ? "true" : "false";
      return def;
     }

   double   GetArrayDouble(const string path, const int idx, const string key, const double def = 0.0)
     {
      int arr = Find(path);
      int elem = ChildByIdx(arr, idx);
      if(elem < 0)
         return def;
      int c = ChildByKey(elem, key);
      if(c < 0)
         return def;
      if(m_type[c] == AGI_J_NUM)
         return m_num[c];
      if(m_type[c] == AGI_J_STR)
         return StringToDouble(m_sval[c]);
      return def;
     }
  };
//+------------------------------------------------------------------+
