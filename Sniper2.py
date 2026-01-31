import time, threading, requests, json, http.server, socketserver, os, sys
from kucoin.client import Trade, Market
from kucoin.exceptions import KucoinAPIException

# ======================================================
# ========= إعدادات البوت (v4.9 Render Live Final) =========
# ======================================================

BOT_NAME = "🔴 LIVE Sniper v4.9 (Render)"

# --- إعدادات التداول (الهجومية للرصيد الصغير) ---
MAX_POSITIONS = 1         
RISK_PER_TRADE = 0.95    
STOP_LOSS_HARD = 4.0     
HARD_PROFIT_LOCK = 20.0  

# --- فلترة السوق ---
BTC_MA_PERIOD = 12
MOMENTUM_CHANGE_RATE = 3.0
MIN_VOL_24H = 1_000_000
BUY_PRESSURE_RATIO = 2.2
MAX_SPREAD = 0.50
REENTRY_DELAY = 120
SCAN_INTERVAL = 5

SHARIA_BLACKLIST = ["ETHW", "ETC", "LUNC", "USTC"]

# --- بيانات الدخول (API) ---
API_KEY = "6949ac06b286f200011a49f1"
API_SECRET = "446fc24f-3e0f-4c27-8e74-a84d421e2fd8"
API_PASS = "711896610"

# --- بيانات التيليجرام ---
TELE_TOKEN = "8533801924:AAHe1AC8dgfZ3-43vaoViZYIIeLIhAgw2Mk"
CHAT_ID = "1788260393"

active_trades = {}
recently_closed = {}
lock = threading.Lock()
total_wins = 0
total_losses = 0
LAST_ALERT = 0
ALERT_DELAY = 1.5
btc_trend_status = "Neutral"

# تهيئة عميل KuCoin
try:
    # استخدام sandbox=False للتداول الحقيقي
    trade_client = Trade(API_KEY, API_SECRET, API_PASS, sandbox=False)
    market_client = Market(url='https://api.kucoin.com')
    print("✅ Connected to KuCoin API successfully.")
except Exception as e:
    print(f"❌ Error connecting to KuCoin: {e}")

# ======================================================
# ========= دوال النظام والاتصال =========
# ======================================================

def run_web_server():
    """ Web Server مخصص لمنع البوت من النوم على Render """
    class SimpleHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-type', 'text/html')
            self.end_headers()
            self.wfile.write(b"Bot is Active and Hunting!")
        def log_message(self, format, *args): return 

    # استلام المنفذ من متغيرات بيئة Render (مهم جداً)
    port = int(os.environ.get("PORT", 8080))
    print(f"📡 Web Server started on port {port}")
    with socketserver.TCPServer(("", port), SimpleHandler) as httpd:
        httpd.serve_forever()

def send_alert(title, body, color="green", raw=False):
    """ إرسال تنبيهات إلى تيليجرام """
    global LAST_ALERT
    now = time.time()
    if not raw and now - LAST_ALERT < ALERT_DELAY:
        return
    LAST_ALERT = now
    icons = {"green":"🚀", "red":"💥", "yellow":"⚠️", "blue":"🤖", "purple":"📊"}
    prefix = icons.get(color, "📢")
    msg = body if raw else f"<b>{prefix} {title}</b>\n{body}\n─────────────\n<i>{BOT_NAME}</i>"
    url = f"https://api.telegram.org/bot{TELE_TOKEN}/sendMessage"
    try: 
        requests.post(url, json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML"}, timeout=5)
    except Exception as e:
        print(f"Telegram Error: {e}")

def get_real_balance():
    """ جلب رصيد USDT الحقيقي """
    try:
        acc = trade_client.get_accounts()
        for bal in acc['data']:
            if bal['currency'] == 'USDT' and bal['type'] == 'trade':
                return float(bal['available'])
    except Exception as e:
        print(f"Error getting balance: {e}")
    return 0.0

def place_order(symbol, side, funds_or_size):
    """ تنفيذ أمر الشراء أو البيع """
    try:
        formatted_sym = symbol.lower()
        
        if side == 'buy':
            # الشراء: نمرر المبلغ (funds)
            order = trade_client.create_market_order(formatted_sym, side, funds=funds_or_size)
        elif side == 'sell':
            # البيع: نمرر الكمية (size)
            order = trade_client.create_market_order(formatted_sym, side, size=funds_or_size)
        
        return order
    except KucoinAPIException as e:
        # معالجة أخطاء KuCoin المعروفة
        if "Order size below minimum" in e.message:
            send_alert("❌ رفض البورصة", f"الرصيد أقل من الحد الأدنى للطلب.\nالزوج: {symbol}", "red")
        elif "Insufficient funds" in e.message:
            send_alert("❌ رصيد غير كاف", f"لا يوجد USDT كافٍ.\nالزوج: {symbol}", "red")
        else:
            send_alert("❌ خطأ API", f"{symbol}\n{e.message}", "red")
    except Exception as e:
        send_alert("❌ خطأ", f"{symbol}\n{str(e)}", "red")
    return None

def get_btc_trend():
    global btc_trend_status
    try:
        url = f"https://api.kucoin.com/api/v1/market/candles?type=1day&symbol=BTC-USDT&limit=15"
        r = requests.get(url, timeout=3).json()
        data = r.get("data", [])
        if len(data) < BTC_MA_PERIOD: return False, "Wait"
        closes = [float(d[2]) for d in reversed(data)]
        sma = sum(closes[-BTC_MA_PERIOD:]) / BTC_MA_PERIOD
        current_price = closes[-1]
        is_bullish = current_price > sma
        btc_trend_status = "🟢 Bull" if is_bullish else "🔴 Bear"
        return is_bullish, btc_trend_status
    except: return False, "Err"

# ======================================================
# ========= حلقة المراقبة الحية =========
# ======================================================

def monitor_trade(symbol, entry_price, usdt_invested):
    global total_wins, total_losses
    
    send_alert("🔴 Live Entry", f"الزوج: {symbol}\nالدخول: {entry_price}\nالمبلغ: {usdt_invested:.2f} USDT", "blue")

    while symbol in active_trades:
        try:
            r = requests.get(f"https://api.kucoin.com/api/v1/market/stats?symbol={symbol}").json()
            curr = float(r['data']['last'])
            
            # حساب النسبة المئوية للربح/الخسارة
            pnl = ((curr - entry_price) / entry_price) * 100
            
            exit_now, reason = False, ""
            
            # شروط الخروج
            if pnl <= -STOP_LOSS_HARD:
                exit_now, reason = True, "STOP LOSS"
            elif pnl >= HARD_PROFIT_LOCK:
                exit_now, reason = True, "TARGET 20%"

            if exit_now:
                # جلب رصيد العملة المحددة للبيع
                curr_code = symbol.split('-')[0]
                acc = trade_client.get_accounts()
                available_qty = 0.0
                for bal in acc['data']:
                    if bal['currency'] == curr_code and bal['type'] == 'trade':
                        available_qty = float(bal['available'])
                        break
                
                if available_qty > 0:
                    send_alert("🔄 جاري البيع...", f"الزوج: {symbol}\nالكمية: {available_qty}", "yellow")
                    order = place_order(symbol, 'sell', available_qty)
                    if order:
                        estimated_val = available_qty * curr
                        with lock:
                            if symbol in active_trades: del active_trades[symbol]
                            recently_closed[symbol] = time.time()
                            if pnl > 0: total_wins += 1
                            else: total_losses += 1
                        send_alert("✅ تم البيع", f"الزوج: {symbol}\nالنتيجة: {pnl:+.2f}%\nالمحصل: {estimated_val:.2f}$", "red" if pnl < 0 else "green")
                break
            time.sleep(2)
        except Exception as e:
            print(f"Monitor Error: {e}")
            time.sleep(5)

def handle_telegram_commands():
    global active_trades
    last_update_id = 0
    while True:
        try:
            url = f"https://api.telegram.org/bot{TELE_TOKEN}/getUpdates?offset={last_update_id+1}&timeout=30"
            updates = requests.get(url).json()
            for update in updates.get("result", []):
                last_update_id = update["update_id"]
                cmd = update.get("message", {}).get("text", "")
                if cmd == "تقرير":
                    balance = get_real_balance()
                    s_list = ""
                    for s, info in active_trades.items():
                        try:
                            rs = requests.get(f"https://api.kucoin.com/api/v1/market/stats?symbol={s}").json()
                            cp = float(rs['data']['last'])
                            pnl = ((cp - info['entry'])/info['entry'])*100
                            s_list += f"🔴 {s}: {pnl:+.2f}%\n"
                        except: pass
                    
                    report = (
                        f"📅 تقرير التداول الحي (Render)\n----------------\n"
                        f"الرصيد الحقيقي: {balance:.2f} USDT\n"
                        f"الفوز: {total_wins} | الخسارة: {total_losses}\n"
                        f"----------------\n{s_list or 'لا توجد صفقات'}"
                    )
                    send_alert("تقرير", report, raw=True)
        except: pass

def run_bot():
    # بدء السيرفر لمنع النوم (مهم لـ Render)
    threading.Thread(target=run_web_server, daemon=True).start()
    # بدء مستمع الأوامر
    threading.Thread(target=handle_telegram_commands, daemon=True).start()
    
    # تأكيد البدء
    send_alert("🚀 بدء العمل", "تم تشغيل البوت على Render بنجاح.\nجاري مسح السوق...", "blue")

    while True:
        try:
            if len(active_trades) < MAX_POSITIONS:
                balance = get_real_balance()
                
                # إذا كان الرصيد قليلاً جداً، ننتظر لكي لا نزعج API
                if balance < 1.0:
                    time.sleep(60)
                    continue

                # فلتر البيتكوين
                is_btc_ok, _ = get_btc_trend()
                if not is_btc_ok: 
                    time.sleep(30)
                    continue

                r = requests.get("https://api.kucoin.com/api/v1/market/allTickers").json()
                for t in sorted(r["data"]["ticker"], key=lambda x: float(x["changeRate"]), reverse=True):
                    sym = t["symbol"]
                    if not sym.endswith("-USDT") or "3L" in sym or "3S" in sym or sym.split("-")[0] in SHARIA_BLACKLIST: continue
                    
                    with lock:
                        if sym in active_trades or (sym in recently_closed and time.time()-recently_closed[sym] < REENTRY_DELAY): continue
                    
                    chg, last, vol = float(t["changeRate"])*100, float(t["last"]), float(t["volValue"])
                    
                    if vol > MIN_VOL_24H and chg >= MOMENTUM_CHANGE_RATE:
                        fund_amount = balance * RISK_PER_TRADE
                        
                        # محاولة الشراء
                        order = place_order(sym, 'buy', fund_amount)
                        if order:
                            with lock:
                                active_trades[sym] = {"entry": last, "funds": fund_amount}
                                recently_closed[sym] = time.time() # منع إعادة الدخول فوراً
                            
                            threading.Thread(target=monitor_trade, args=(sym, last, fund_amount), daemon=True).start()
                            break
            time.sleep(SCAN_INTERVAL)
        except Exception as e:
            print(f"Main Loop Error: {e}")
            time.sleep(5)

if __name__ == "__main__":
    run_bot()
