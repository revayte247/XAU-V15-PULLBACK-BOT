import os, time, threading, requests, random, json
from flask import Flask
import yfinance as yf
import pandas as pd
import ta
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone, timedelta

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

app = Flask(__name__)
last_price = 0
last_rsi = 0
last_check = "Never"
active_trade = None
journal = []
stats = {"wins": 0, "losses": 0, "total_pnl": 0.0, "total_pnl_pct": 0.0, "tp_hits": 0, "sl_hits": 0}
trade_lock = threading.Lock()
JOURNAL_FILE = "journal.json"

def load_journal():
    global journal, stats
    try:
        if os.path.exists(JOURNAL_FILE):
            with open(JOURNAL_FILE, "r") as f:
                data = json.load(f)
                journal = data.get("journal", [])
                saved = data.get("stats", {})
                # keep old stats compatible
                for k in stats:
                    if k in saved: stats[k] = saved[k]
                print(f"LOADED {len(journal)} TRADES FROM FILE", flush=True)
    except Exception as e:
        print(f"LOAD JOURNAL FAIL {e}", flush=True)

def save_journal():
    try:
        with open(JOURNAL_FILE, "w") as f:
            json.dump({"journal": journal, "stats": stats}, f)
    except Exception as e:
        print(f"SAVE JOURNAL FAIL {e}", flush=True)

load_journal()

def lagos_time():
    return (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%H:%M:%S")

def lagos_datetime():
    return (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")

def lagos_hour():
    return (datetime.now(timezone.utc) + timedelta(hours=1)).hour

def send_tg(text):
    for attempt in range(3):
        try:
            r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                      json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=12)
            if r.status_code == 200:
                return True
        except Exception as e:
            print(f"SEND FAIL {e}", flush=True)
        time.sleep(2)
    return False

def get_spot_price():
    urls = ["https://api.gold-api.com/price/XAU","https://api.metals.live/v1/spot"]
    for url in urls:
        try:
            r = requests.get(url, timeout=8).json()
            if "price" in r: return float(r["price"])
            if isinstance(r, list) and len(r)>0 and "gold" in r[0]: return float(r[0]["gold"])
        except: continue
    return None

def _download_history():
    time.sleep(random.uniform(0.5,1))
    df = yf.download("GC=F", period="7d", interval="15m", progress=False, auto_adjust=True, threads=False)
    if df.empty: return None
    if isinstance(df.columns, pd.MultiIndex): df.columns = df.columns.get_level_values(0)
    df = df.dropna()
    close = df['Close']
    vol = df['Volume'] if 'Volume' in df.columns else None
    if len(close) < 100: return None
    ema9 = float(ta.trend.ema_indicator(close, window=9).iloc[-1])
    ema20 = float(ta.trend.ema_indicator(close, window=20).iloc[-1])
    ema50 = float(ta.trend.ema_indicator(close, window=50).iloc[-1])
    ema200 = float(ta.trend.ema_indicator(close, window=200).iloc[-1] if len(close)>=200 else ta.trend.ema_indicator(close, window=100).iloc[-1])
    rsi = float(ta.momentum.rsi(close, window=14).iloc[-1])
    rsi_prev = float(ta.momentum.rsi(close, window=14).iloc[-2])
    roc = float(ta.momentum.roc(close, window=9).iloc[-1])
    fut_price = float(close.iloc[-1])
    prev_close = float(close.iloc[-2])
    low_now = float(df['Low'].iloc[-1])
    high_now = float(df['High'].iloc[-1])
    vol_avg = float(vol.rolling(20).mean().iloc[-1]) if vol is not None and len(vol)>=20 else 0
    vol_now = float(vol.iloc[-1]) if vol is not None else 0
    vol_prev = float(vol.iloc[-2]) if vol is not None and len(vol)>=2 else 0
    if vol_avg == 0 or vol_now == 0 or pd.isna(vol_avg) or pd.isna(vol_now):
        vol_ok = True
        vol_avg = 200; vol_now = 200; vol_prev = 150
    else:
        vol_ok = vol_now >= vol_avg*0.40
    ema9_prev = float(ta.trend.ema_indicator(close, window=9).iloc[-2])
    ema20_prev = float(ta.trend.ema_indicator(close, window=20).iloc[-2])
    ema_spread = (max(ema9, ema20, ema50) - min(ema9, ema20, ema50)) / fut_price * 100
    return {"ema9":ema9,"ema20":ema20,"ema50":ema50,"ema200":ema200,"rsi":rsi,"rsi_prev":rsi_prev,"roc":roc,"fut_price":fut_price,"prev_close":prev_close,"low_now":low_now,"high_now":high_now,"vol_ok":vol_ok,"vol_now":vol_now,"vol_avg":vol_avg,"vol_prev":vol_prev,"ema9_slope_up":ema9>ema9_prev,"ema9_slope_down":ema9<ema9_prev,"ema_spread":ema_spread}

def get_history():
    for retry in range(2):
        try:
            with ThreadPoolExecutor(max_workers=1) as ex:
                future = ex.submit(_download_history)
                result = future.result(timeout=30)
                if result is not None:
                    return result
        except Exception as e:
            print(f"HISTORY FAIL retry {retry} {e}", flush=True)
        time.sleep(10)
    return None

def get_data():
    spot = get_spot_price()
    hist = get_history()
    if hist is None: return None
    if spot is None: spot = hist["fut_price"] - 18.0
    premium = hist["fut_price"] - spot
    return {"price":spot,"fut_price":hist["fut_price"],"ema9":hist["ema9"]-premium,"ema20":hist["ema20"]-premium,"ema50":hist["ema50"]-premium,"ema200":hist["ema200"]-premium,"rsi":hist["rsi"],"rsi_prev":hist["rsi_prev"],"roc":hist["roc"],"vol_ok":hist["vol_ok"],"vol_now":hist["vol_now"],"vol_avg":hist["vol_avg"],"vol_prev":hist["vol_prev"],"ema9_slope_up":hist["ema9_slope_up"],"ema9_slope_down":hist["ema9_slope_down"],"ema_spread":hist["ema_spread"],"prev_close":hist["prev_close"],"low_now":hist["low_now"]-premium,"high_now":hist["high_now"]-premium}

def close_trade(exit_price, reason):
    global active_trade
    with trade_lock:
        if not active_trade: return
        entry = active_trade["entry"]
        direction = active_trade["dir"]
        pnl = (exit_price - entry) if direction == "BUY" else (entry - exit_price)
        pnl_pct = (pnl / entry) * 100
        is_win = pnl > 0
        journal.append({"dir":direction,"entry":entry,"exit":exit_price,"tp":active_trade["tp"],"sl":active_trade["sl"],"reason":reason,"pnl":pnl,"pnl_pct":pnl_pct,"win":is_win,"entry_time":active_trade.get("entry_time",""),"exit_time":lagos_datetime()})
        stats["total_pnl"] += pnl
        stats["total_pnl_pct"] += pnl_pct
        if is_win: stats["wins"] += 1
        else: stats["losses"] += 1
        # NEW: TP / SL counters
        if "TP HIT" in reason: stats["tp_hits"] += 1
        if "SL HIT" in reason: stats["sl_hits"] += 1
        save_journal()
        total = stats["wins"] + stats["losses"]
        win_rate = (stats["wins"] / total * 100) if total > 0 else 0
        emoji = "✅" if is_win else "❌"
        send_tg(f"{emoji} <b>{reason} {direction}</b>\n{entry:.2f} -&gt; {exit_price:.2f}\nPnL: {pnl:+.2f} ({pnl_pct:+.2f}%)\n--- JOURNAL ---\nWins: {stats['wins']} | Losses: {stats['losses']} | Win Rate: {win_rate:.1f}%\nTP Hits: {stats['tp_hits']} | SL Hits: {stats['sl_hits']}\nTotal PnL: {stats['total_pnl']:+.2f} ({stats['total_pnl_pct']:+.2f}%)\nTotal Trades: {total}")
        active_trade = None

def check_fast_loop():
    global active_trade
    print("V15 FAST LOOP STARTED", flush=True)
    while True:
        try:
            if active_trade:
                spot = get_spot_price()
                if spot is not None:
                    entry = active_trade["entry"]
                    if active_trade["dir"] == "BUY":
                        if spot >= active_trade["tp"]: close_trade(spot, "TP HIT BUY")
                        elif spot <= active_trade["sl"]: close_trade(spot, "SL HIT BUY")
                    else:
                        if spot <= active_trade["tp"]: close_trade(spot, "TP HIT SELL")
                        elif spot >= active_trade["sl"]: close_trade(spot, "SL HIT SELL")
            time.sleep(5)
        except Exception as e:
            print(f"FAST ERR {e}", flush=True); time.sleep(5)

def check_market():
    global last_price, last_rsi, last_check, active_trade
    print("MARKET V15.2 PULLBACK + TP/SL COUNTER STARTED", flush=True)
    while True:
        try:
            d = get_data()
            if d is None:
                print("NO DATA - retry in 60s", flush=True)
                time.sleep(60); continue
            price = d["price"]; ema9=d["ema9"]; ema20=d["ema20"]; ema50=d["ema50"]; ema200=d["ema200"]; rsi=d["rsi"]; roc=d["roc"]
            last_price=price; last_rsi=rsi; last_check=lagos_time()
            print(f"CHECK {price:.2f} RSI {rsi:.1f} ROC {roc:.4f} EMA20 {ema20:.2f} EMA50 {ema50:.2f} DIST20 {abs(price-ema20)/price*100:.3f}%", flush=True)
            if active_trade:
                time.sleep(90); continue
            hour = lagos_hour()
            if hour < 8 or hour >= 17:
                print(f"OUT OF SESSION {hour} SKIP", flush=True); time.sleep(120); continue
            dist_20 = abs(price-ema20)/price*100
            buy_trend = (price > ema200) and (price > ema50)
            buy_pullback = (dist_20 < 0.18) and (d["low_now"] <= ema20 * 1.001) and (price > ema20)
            buy_bounce = (ema9 > ema20) and d["ema9_slope_up"] and (price > d["prev_close"])
            buy_rsi = (45 < rsi < 62) and (rsi > d["rsi_prev"])
            buy_mom = (roc > 0.02) and (d["vol_now"] > d["vol_prev"])
            sell_trend = (price < ema200) and (price < ema50)
            sell_pullback = (dist_20 < 0.18) and (d["high_now"] >= ema20 * 0.999) and (price < ema20)
            sell_bounce = (ema9 < ema20) and d["ema9_slope_down"] and (price < d["prev_close"])
            sell_rsi = (38 < rsi < 55) and (rsi < d["rsi_prev"])
            sell_mom = (roc < -0.02) and (d["vol_now"] > d["vol_prev"])
            buy_filters = [
                (f"1. Trend Price>EMA200 + EMA50 {ema50:.2f}", buy_trend),
                (f"2. Pullback Touched EMA20 Dist {dist_20:.3f}%", buy_pullback),
                (f"3. Bounce EMA9>EMA20 + Close Up", buy_bounce),
                (f"4. RSI Turning Up {d['rsi_prev']:.1f} -> {rsi:.1f}", buy_rsi),
                (f"5. MOM ROC {roc:.3f}% + Vol Building", buy_mom),
            ]
            sell_filters = [
                (f"1. Trend Price<EMA200 + EMA50 {ema50:.2f}", sell_trend),
                (f"2. Pullback Touched EMA20 Dist {dist_20:.3f}%", sell_pullback),
                (f"3. Rejection EMA9<EMA20 + Close Down", sell_bounce),
                (f"4. RSI Turning Down {d['rsi_prev']:.1f} -> {rsi:.1f}", sell_rsi),
                (f"5. MOM ROC {roc:.3f}% + Vol Building", sell_mom),
            ]
            buy_score = sum(1 for _,ok in buy_filters if ok)
            sell_score = sum(1 for _,ok in sell_filters if ok)
            if buy_score == 5:
                tp=price+40; sl=price-20
                details="\n".join([f"{'✅' if ok else '❌'} {name}" for name,ok in buy_filters])
                if send_tg(f"🔁 <b>BUY 5/5 PULLBACK V15.2</b>\nSPOT {price:.2f} FUT {d['fut_price']:.2f}\nEntry {price:.2f}\nTP {tp:.2f} (+$40)\nSL {sl:.2f} (-$20)\nEMA50 {ema50:.2f}\n\n{details}\nScore {buy_score}/5"):
                    with trade_lock:
                        active_trade={"dir":"BUY","entry":price,"tp":tp,"sl":sl,"entry_time":lagos_datetime()}
            elif sell_score == 5:
                tp=price-40; sl=price+20
                details="\n".join([f"{'✅' if ok else '❌'} {name}" for name,ok in sell_filters])
                if send_tg(f"🔁 <b>SELL 5/5 PULLBACK V15.2</b>\nSPOT {price:.2f} FUT {d['fut_price']:.2f}\nEntry {price:.2f}\nTP {tp:.2f} (-$40)\nSL {sl:.2f} (+$20)\nEMA50 {ema50:.2f}\n\n{details}\nScore {sell_score}/5"):
                    with trade_lock:
                        active_trade={"dir":"SELL","entry":price,"tp":tp,"sl":sl,"entry_time":lagos_datetime()}
            time.sleep(120)
        except Exception as e:
            print(f"ERR {e}", flush=True); time.sleep(60)

def telegram_loop():
    global last_price
    offset=0
    while True:
        try:
            r=requests.get(f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates", params={"offset":offset,"timeout":25}, timeout=30).json()
            for upd in r.get("result", []):
                offset=upd["update_id"]+1
                text=upd.get("message",{}).get("text",""); chat=str(upd.get("message",{}).get("chat",{}).get("id",""))
                if chat!=CHAT_ID: continue
                if "/status" in text or "/start" in text:
                    tr="No trade" if not active_trade else f"{active_trade['dir']} {active_trade['entry']:.2f}"
                    send_tg(f"✅ <b>V15.2 PULLBACK LIVE</b>\nSPOT {last_price:.2f}\n{tr}\nLast {last_check} Lagos\nSaved Trades: {len(journal)} | TP: {stats['tp_hits']} SL: {stats['sl_hits']}")
                elif "/pnl" in text or "/stats" in text:
                    total = stats["wins"] + stats["losses"]
                    wr = (stats["wins"]/total*100) if total>0 else 0
                    send_tg(f"📊 <b>V15 PNL STATS</b>\nWins: {stats['wins']}\nLosses: {stats['losses']}\nWin Rate: {wr:.1f}%\nTP Hits: {stats['tp_hits']}\nSL Hits: {stats['sl_hits']}\nTotal PnL: {stats['total_pnl']:+.2f} ({stats['total_pnl_pct']:+.2f}%)\nTotal Trades: {total}")
                elif "/journal" in text or "/alltrades" in text:
                    if not journal:
                        send_tg("📓 <b>V15 JOURNAL EMPTY</b>\nNo closed trades yet.")
                    else:
                        lines = [f"📓 <b>V15 ALL TRADES ({len(journal)})</b>\n"]
                        for t in journal[-10:]:
                            e = "✅" if t["win"] else "❌"
                            lines.append(f"{e} {t['dir']} {t['entry']:.2f} -> {t['exit']:.2f} | {t['pnl']:+.2f} ({t['pnl_pct']:+.2f}%) | {t['reason']} | {t.get('entry_time','')}")
                        send_tg("\n".join(lines))
        except: time.sleep(3)

@app.route("/")
def home(): return f"V15.2 PULLBACK {last_price} {last_check} | Wins {stats['wins']} Losses {stats['losses']} PnL {stats['total_pnl']:.2f} Saved {len(journal)} TP {stats['tp_hits']} SL {stats['sl_hits']}"

threading.Thread(target=telegram_loop, daemon=True).start()
threading.Thread(target=check_market, daemon=True).start()
threading.Thread(target=check_fast_loop, daemon=True).start()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port)
