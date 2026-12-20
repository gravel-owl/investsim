from flask import Flask, request, jsonify
import redis
import json
import pymysql
import os
import random
import time
import math
from datetime import datetime, timedelta
from urllib.parse import unquote
import yfinance as yf
import pandas as pd

app = Flask(__name__)

# Redis 클라이언트 설정
redis_host = os.environ.get('REDIS_HOST')
redis_client = redis.Redis(host=redis_host, port=6379, decode_responses=True)

# DB 연결 헬퍼 함수
def get_db_connection():
    return pymysql.connect(
        host=os.environ.get('DB_HOST'), 
        user=os.environ.get('DB_USER', 'root'), 
        password=os.environ.get('DB_PASSWORD'), 
        db=os.environ.get('DB_NAME', 'stock_db'),
        cursorclass=pymysql.cursors.DictCursor
    )

# Redis 연결 대기
def wait_for_redis():
    while True:
        try:
            if redis_client.ping():
                print("✅ Redis Connected!")
                return True
        except redis.ConnectionError:
            print("⏳ Waiting for Redis...")
            time.sleep(2)
        except Exception as e:
            time.sleep(2)

wait_for_redis()

# 종목 설정
TICKERS = {
    "Samsung Electronics": "005930.KS",
    "SK Hynix": "000660.KS",
    "Naver": "035420.KS",
    "Kakao": "035720.KS",
    "Hyundai Motor": "005380.KS",
    "Apple": "AAPL",
    "Tesla": "TSLA",
    "Google": "GOOGL",
    "Microsoft": "MSFT",
    "USD/KRW": "KRW=X"
}

def get_currency(ticker_name):
    if ticker_name in ["Samsung Electronics", "SK Hynix", "Naver", "Kakao", "Hyundai Motor"]:
        return "KRW"
    return "USD"

START_OFFSET = 300 

# 주가 및 배당금 데이터 수집 및 캐싱
def fetch_and_cache_real_data():
    if redis_client.exists("global:stock_data") and redis_client.exists("global:dividends"):
        print("✅ Using Cached Stock & Dividend Data")
        return

    print("⬇️ Downloading & Synchronizing Stock Data...")
    all_data = {}
    all_dividends = {} 
    
    try:
        master_ticker = TICKERS["Samsung Electronics"]
        df_master = yf.download(master_ticker, start="2020-01-01", progress=False)
        master_index = df_master.index
        
        for name, ticker in TICKERS.items():
            print(f"   Processing {name}...")
            
            dividends = None
            
            if ticker == master_ticker:
                df = df_master
                if 'Dividends' in df.columns:
                    dividends = df['Dividends'][df['Dividends'] > 0]
                else:
                    dividends = yf.Ticker(ticker).dividends
            else:
                df = yf.download(ticker, start="2020-01-01", progress=False)
                dividends = yf.Ticker(ticker).dividends
            
            if dividends is not None and not dividends.empty:
                div_dict = {}
                for date, value in dividends.items():
                    if value > 0:
                        date_str = date.strftime('%Y-%m-%d')
                        div_dict[date_str] = float(value)
                all_dividends[name] = div_dict

            if df.empty: continue

            # 종목마다 휴장일이나 상장일이 달라 데이터 길이가 다를 수 있음.
            # 삼성전자(master) 날짜를 기준으로 모든 종목의 날짜를 맞추고
            # 빈 날짜는 직전/직후 데이터로 채워 데이터 무결성을 보장함.
            df_aligned = df.reindex(master_index, method='ffill')
            df_aligned = df_aligned.fillna(method='bfill').fillna(0)

            prices = df_aligned['Close'].values.flatten().tolist()
            
            if name == "USD/KRW":
                prices = [float(p) for p in prices]
            elif get_currency(name) == "KRW":
                prices = [int(p) for p in prices]
            else:
                prices = [round(float(p), 2) for p in prices]

            dates = master_index.strftime('%Y-%m-%d').tolist()
            all_data[name] = { "prices": prices, "dates": dates }
        
        redis_client.set("global:stock_data", json.dumps(all_data))
        redis_client.set("global:dividends", json.dumps(all_dividends))
        print("✅ Data Sync Complete (With Dividends)!")
        
    except Exception as e:
        print(f"❌ Error: {e}")

fetch_and_cache_real_data()

def get_current_user():
    try:
        # Node.js가 생성한 쿠키('stock_sid')를 파싱하여 Session ID를 추출.
        # Python 서버는 별도의 로그인 로직 없이, Redis에 저장된 Node.js의 세션 데이터를
        # 직접 조회함으로써 인증 상태를 공유함.
        raw_cookie = request.cookies.get('stock_sid')
        if not raw_cookie: return None
        cookie_value = unquote(raw_cookie)
        session_id = cookie_value[2:].split('.')[0] if cookie_value.startswith('s:') else cookie_value.split('.')[0]
        data = redis_client.get(f"sess:{session_id}")
        return json.loads(data).get('user') if data else None
    except:
        return None

def get_user_sim_date_str(user_id):
    try:
        day_idx = int(redis_client.get(f"sim:{user_id}:day"))
        global_data = json.loads(redis_client.get("global:stock_data"))
        dates = global_data["Samsung Electronics"]["dates"]
        return dates[day_idx] if day_idx < len(dates) else "End"
    except:
        return "Unknown"

def calculate_and_record_asset(user_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT money, money_usd FROM users WHERE id=%s", (user_id,))
            row = cursor.fetchone()
            cash_krw = float(row['money'])
            cash_usd = float(row['money_usd'])
            
            rate = float(redis_client.get(f"sim:{user_id}:price:USD/KRW") or 1300)
            
            cursor.execute("SELECT company_name, quantity, currency FROM holdings WHERE user_id=%s", (user_id,))
            holdings = cursor.fetchall()
            
            stock_value_krw = 0
            for h in holdings:
                price = redis_client.get(f"sim:{user_id}:price:{h['company_name']}")
                if price:
                    p = float(price)
                    val = p * h['quantity']
                    if h['currency'] == 'USD':
                        val *= rate 
                    stock_value_krw += val
            
            total_asset = cash_krw + (cash_usd * rate) + stock_value_krw
            sim_date = get_user_sim_date_str(user_id)
            
            cursor.execute("SELECT id FROM asset_history WHERE user_id=%s AND sim_date=%s", (user_id, sim_date))
            existing = cursor.fetchone()
            if existing:
                cursor.execute("UPDATE asset_history SET total_asset=%s WHERE id=%s", (total_asset, existing['id']))
            else:
                cursor.execute("INSERT INTO asset_history (user_id, sim_date, total_asset) VALUES (%s, %s, %s)", (user_id, sim_date, total_asset))
        conn.commit()
        return total_asset
    except Exception as e:
        print(f"Asset Rec Error: {e}")
        return 0
    finally:
        conn.close()

def ensure_user_simulation(user_id):
    day_key = f"sim:{user_id}:day"
    price_key = f"sim:{user_id}:prices"
    
    if not redis_client.get(day_key) or not redis_client.get(price_key):
        global_data_raw = redis_client.get("global:stock_data")
        if not global_data_raw:
            fetch_and_cache_real_data()
            global_data_raw = redis_client.get("global:stock_data")
            
        global_data = json.loads(global_data_raw)
        redis_client.set(day_key, START_OFFSET)
        
        initial_prices = {}
        
        for name in TICKERS.keys():
            if name not in global_data: continue
            prices_list = global_data[name]["prices"]
            dates_list = global_data[name]["dates"]
            
            history_key = f"sim:{user_id}:history:{name}"
            redis_client.delete(history_key)
            
            limit = min(len(prices_list), START_OFFSET + 1)
            for i in range(limit):
                real_date = dates_list[i]
                real_price = prices_list[i]
                if name == "USD/KRW":
                    if i == limit - 1:
                        redis_client.set(f"sim:{user_id}:price:{name}", real_price)
                    continue

                prev = prices_list[i-1] if i > 0 else real_price
                open_p = prev
                close_p = real_price
                high_p = max(open_p, close_p) * random.uniform(1.00, 1.02)
                low_p = min(open_p, close_p) * random.uniform(0.98, 1.00)
                
                candle = {"x": real_date, "y": [open_p, high_p, low_p, close_p]}
                redis_client.rpush(history_key, json.dumps(candle))
                
                if i == limit - 1:
                    initial_prices[name] = close_p
                    redis_client.set(f"sim:{user_id}:price:{name}", close_p)

        redis_client.set(price_key, json.dumps(initial_prices))
        calculate_and_record_asset(user_id)

def advance_simulation(user_id, days_to_advance):
    current_idx = int(redis_client.get(f"sim:{user_id}:day"))
    global_data = json.loads(redis_client.get("global:stock_data"))
    
    ref_dates = global_data["Samsung Electronics"]["dates"]
    max_len = len(ref_dates)
    
    target_idx = current_idx + days_to_advance
    if target_idx >= max_len: target_idx = max_len - 1
    
    actual_steps = target_idx - current_idx
    if actual_steps <= 0: return {"success": False, "message": "End of data"}

    pipe = redis_client.pipeline()
    
    for name in TICKERS.keys():
        if name not in global_data: continue
        prices = global_data[name]["prices"]
        
        if name == "USD/KRW":
            pipe.set(f"sim:{user_id}:price:{name}", prices[target_idx])
            continue

        prev_p_raw = redis_client.get(f"sim:{user_id}:price:{name}")
        prev_price = float(prev_p_raw) if prev_p_raw else prices[current_idx]
        
        for i in range(1, actual_steps + 1):
            idx = current_idx + i
            real_close = prices[idx]
            real_date = ref_dates[idx] 
            
            open_p = prev_price
            close_p = real_close
            high_p = max(open_p, close_p) * random.uniform(1.00, 1.02)
            low_p = min(open_p, close_p) * random.uniform(0.98, 1.00)
            
            # 캔들 데이터 생성
            # 실제 종가(Close)를 기반으로 고가/저가를 랜덤 생성하여 
            # 프론트엔드 차트에서 사용할 캔들(OHLC) 데이터를 Redis List에 저장.
            candle = {"x": real_date, "y": [open_p, high_p, low_p, close_p]}
            pipe.rpush(f"sim:{user_id}:history:{name}", json.dumps(candle))
            prev_price = close_p

            # 날짜가 변경될 때마다, 해당 날짜에 배당금을 지급하는 종목이 있는지 체크하고
            # 보유자에게 현금을 지급하는 함수를 호출함.
            if name == "Samsung Electronics":
                 process_dividends(user_id, real_date)
            
        pipe.set(f"sim:{user_id}:price:{name}", prev_price)

    pipe.set(f"sim:{user_id}:day", target_idx)
    pipe.execute()
    
    calculate_and_record_asset(user_id)
    display_day = target_idx - START_OFFSET + 1
    return {"success": True, "day": f"{display_day} ({ref_dates[target_idx]})"}

def process_dividends(user_id, current_date_str):
    dividends_raw = redis_client.get("global:dividends")
    if not dividends_raw: return
    
    all_dividends = json.loads(dividends_raw)
    conn = get_db_connection()
    
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT company_name, quantity, currency FROM holdings WHERE user_id=%s", (user_id,))
            holdings = cursor.fetchall()
            
            logs = []

            for h in holdings:
                company = h['company_name']
                qty = h['quantity']
                currency = h['currency']
                
                if qty <= 0: continue

                company_divs = all_dividends.get(company, {})
                div_amount_per_share = company_divs.get(current_date_str)
                
                if div_amount_per_share:
                    total_payout = float(div_amount_per_share) * qty
                    balance_col = "money" if currency == "KRW" else "money_usd"
                    
                    if currency == "KRW":
                        total_payout = int(total_payout)
                    
                    cursor.execute(f"UPDATE users SET {balance_col} = {balance_col} + %s WHERE id=%s", (total_payout, user_id))
                    logs.append((company, total_payout, currency))

            for company, payout, curr in logs:
                cursor.execute("""
                    INSERT INTO trade_logs (user_id, type, company_name, quantity, price, total_price, sim_date, currency) 
                    VALUES (%s, 'DIVIDEND', %s, 0, 0, %s, %s, %s)
                """, (user_id, company, payout, current_date_str, curr))
            
            if logs:
                conn.commit()
                print(f"💰 [Dividend] User {user_id} received dividends on {current_date_str}: {logs}")
            
    except Exception as e:
        print(f"Dividend Process Error: {e}")
        conn.rollback()
    finally:
        conn.close()

@app.route('/trade/next-day', methods=['POST'])
def next_day():
    user = get_current_user()
    if not user: return jsonify({"success": False}), 401
    ensure_user_simulation(user['id'])
    result = advance_simulation(user['id'], 1)
    return jsonify(result)

@app.route('/trade/fast-forward', methods=['POST'])
def fast_forward():
    user = get_current_user()
    if not user: return jsonify({"success": False}), 401
    ensure_user_simulation(user['id'])
    days = int(request.json.get('days', 1))
    result = advance_simulation(user['id'], days)
    if result["success"]: return jsonify(result)
    else: return jsonify(result), 400

@app.route('/trade/jump-to-date', methods=['POST'])
def jump_to_date():
    user = get_current_user()
    if not user: return jsonify({"success": False}), 401
    ensure_user_simulation(user['id'])
    target_date = request.json.get('date')
    global_data = json.loads(redis_client.get("global:stock_data"))
    dates = global_data["Samsung Electronics"]["dates"]
    try:
        target_idx = dates.index(target_date)
        current_idx = int(redis_client.get(f"sim:{user['id']}:day"))
        diff = target_idx - current_idx
        if diff <= 0: return jsonify({"success": False, "message": "Cannot go back"}), 400
        result = advance_simulation(user['id'], diff)
        return jsonify(result)
    except ValueError: return jsonify({"success": False, "message": "Invalid date"}), 400
    except Exception as e: return jsonify({"success": False, "message": str(e)}), 500

@app.route('/trade/list', methods=['GET'])
def get_stock_list():
    user = get_current_user()
    if not user: return jsonify({"day": 1, "stocks": []})
    try:
        ensure_user_simulation(user['id'])
        day_idx = int(redis_client.get(f"sim:{user['id']}:day"))
        global_data = json.loads(redis_client.get("global:stock_data"))
        
        dividends_raw = redis_client.get("global:dividends")
        all_dividends = json.loads(dividends_raw) if dividends_raw else {}

        dates = global_data["Samsung Electronics"]["dates"]
        real_date = dates[day_idx] if day_idx < len(dates) else "End"
        
        sim_year = real_date.split('-')[0] if real_date != "End" else "2023"
        rate = float(redis_client.get(f"sim:{user['id']}:price:USD/KRW") or 1300)

        stocks = []
        for name in TICKERS.keys():
            if name == "USD/KRW": continue 
            price_str = redis_client.get(f"sim:{user['id']}:price:{name}")
            price = float(price_str) if price_str else 0
            currency = get_currency(name)
            
            stock_divs = all_dividends.get(name, {})
            current_year_div = sum(v for k, v in stock_divs.items() if k.startswith(sim_year))
            
            if current_year_div == 0:
                prev_year = str(int(sim_year) - 1)
                current_year_div = sum(v for k, v in stock_divs.items() if k.startswith(prev_year))

            div_yield = 0
            if price > 0 and current_year_div > 0:
                div_yield = (current_year_div / price) * 100

            stocks.append({
                "name": name, 
                "price": price,
                "currency": currency,
                "dividend_yield": round(div_yield, 2)
            })
            
        return jsonify({"day": f"Day {day_idx - START_OFFSET + 1} ({real_date})", "stocks": stocks, "rate": rate})
    except Exception as e: 
        print(f"List Error: {e}")
        return jsonify({"day": "Error", "stocks": []})

def parse_trade_input(data, user_id):
    """매수/매도 입력값 검증 및 서버 Redis 기준 현재 시세 조회."""
    if not isinstance(data, dict):
        return None, None, None, ("잘못된 요청 형식입니다.", 400)

    company = data.get('company')
    if not company or company not in TICKERS or company == "USD/KRW":
        return None, None, None, ("유효하지 않은 종목입니다.", 400)

    raw_qty = data.get('quantity')
    if isinstance(raw_qty, bool):
        return None, None, None, ("수량은 양의 정수여야 합니다.", 400)
    try:
        # 소수 문자열(예: "1.5") 차단 및 정수 변환
        if isinstance(raw_qty, float) and not raw_qty.is_integer():
            return None, None, None, ("수량은 양의 정수여야 합니다.", 400)
        if isinstance(raw_qty, str) and not raw_qty.strip().lstrip('+-').isdigit():
            return None, None, None, ("수량은 양의 정수여야 합니다.", 400)
        quantity = int(raw_qty)
    except (TypeError, ValueError):
        return None, None, None, ("수량은 양의 정수여야 합니다.", 400)

    if quantity <= 0:
        return None, None, None, ("수량은 1주 이상이어야 합니다.", 400)

    ensure_user_simulation(user_id)
    price_raw = redis_client.get(f"sim:{user_id}:price:{company}")
    if price_raw is None:
        return None, None, None, ("현재 종목 시세를 조회할 수 없습니다.", 400)

    try:
        price = float(price_raw)
    except (TypeError, ValueError):
        return None, None, None, ("현재 종목 시세가 유효하지 않습니다.", 500)

    if not math.isfinite(price) or price <= 0:
        return None, None, None, ("현재 종목 시세가 유효하지 않습니다.", 400)

    return company, price, quantity, None


@app.route('/trade/exchange', methods=['POST'])
def exchange_money():
    user = get_current_user()
    if not user: return jsonify({"success": False}), 401
    
    data = request.json or {}
    ex_type = data.get('type')
    try:
        amount = float(data.get('amount'))
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "Invalid amount"}), 400

    if not math.isfinite(amount) or amount <= 0:
        return jsonify({"success": False, "message": "Invalid amount"}), 400
    
    user_id = user['id']
    rate = float(redis_client.get(f"sim:{user['id']}:price:USD/KRW") or 1300)
    
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            if ex_type == 'KRW_TO_USD':
                update_sql = "UPDATE users SET money=money-%s, money_usd=money_usd+%s WHERE id=%s AND money >= %s"
                exchanged_usd = amount / rate
                cursor.execute(update_sql, (amount, exchanged_usd, user_id, amount))
                
                if cursor.rowcount == 0:
                    conn.rollback()
                    return jsonify({"success": False, "message": "원화 잔액이 부족합니다."}), 400
                
                msg = f"{amount:,.0f} KRW -> {exchanged_usd:.2f} USD 환전 완료"
                
            elif ex_type == 'USD_TO_KRW':
                update_sql = "UPDATE users SET money=money+%s, money_usd=money_usd-%s WHERE id=%s AND money_usd >= %s"
                exchanged_krw = amount * rate
                cursor.execute(update_sql, (exchanged_krw, amount, user_id, amount))

                if cursor.rowcount == 0:
                    conn.rollback()
                    return jsonify({"success": False, "message": "달러 잔액이 부족합니다."}), 400

                msg = f"{amount:.2f} USD -> {exchanged_krw:,.0f} KRW 환전 완료"
            else:
                return jsonify({"success": False, "message": "Invalid type"}), 400
                
        conn.commit()
        calculate_and_record_asset(user_id)
        return jsonify({"success": True, "message": msg})
    except Exception as e:
        conn.rollback()
        return jsonify({"success": False, "message": str(e)}), 500
    finally:
        conn.close()

@app.route('/trade/buy', methods=['POST'])
def buy_stock():
    user = get_current_user()
    if not user: return jsonify({"success": False, "message": "Unauthorized"}), 401
    user_id = user['id']
    company, price, quantity, err = parse_trade_input(request.json, user_id)
    if err:
        return jsonify({"success": False, "message": err[0]}), err[1]

    total_cost = round(price * quantity, 2)
    sim_date = get_user_sim_date_str(user_id)
    currency = get_currency(company)
    
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            balance_col = "money" if currency == "KRW" else "money_usd"

            # 조회 후 차감 방식은 동시 요청 시 마이너스 통장 버그를 유발할 수 있음.
            # 따라서 UPDATE 문 내 조건절(money >= total_cost)을 추가하여,
            # DB가 잔액 검사와 차감을 원자적으로 한 번에 수행하도록 함.
            update_sql = f"UPDATE users SET {balance_col} = {balance_col} - %s WHERE id = %s AND {balance_col} >= %s"
            cursor.execute(update_sql, (total_cost, user_id, total_cost))

            if cursor.rowcount == 0:
                conn.rollback()
                return jsonify({"success": False, "message": f"{currency} 잔액이 부족합니다."}), 400
            
            cursor.execute("SELECT * FROM holdings WHERE user_id=%s AND company_name=%s", (user_id, company))
            if cursor.fetchone():
                # MariaDB는 SET 절을 왼쪽에서 오른쪽으로 순차 평가하므로,
                # 기존 quantity를 참조하는 average_price를 quantity보다 먼저 계산해야 함.
                cursor.execute(
                    "UPDATE holdings SET average_price=((average_price*quantity)+%s)/(quantity+%s), quantity=quantity+%s WHERE user_id=%s AND company_name=%s",
                    (total_cost, quantity, quantity, user_id, company)
                )
            else:
                cursor.execute("INSERT INTO holdings (user_id, company_name, quantity, average_price, currency) VALUES (%s, %s, %s, %s, %s)", (user_id, company, quantity, price, currency))
            
            cursor.execute("INSERT INTO trade_logs (user_id, type, company_name, quantity, price, total_price, sim_date, currency) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", (user_id, 'BUY', company, quantity, price, total_cost, sim_date, currency))
        
        conn.commit()
        calculate_and_record_asset(user_id)
        return jsonify({"success": True, "message": "매수 성공", "executed_price": price})
    except Exception as e:
        conn.rollback()
        print(e)
        return jsonify({"success": False, "message": str(e)}), 500
    finally:
        conn.close()

@app.route('/trade/sell', methods=['POST'])
def sell_stock():
    user = get_current_user()
    if not user: return jsonify({"success": False, "message": "Unauthorized"}), 401
    user_id = user['id']
    company, price, quantity, err = parse_trade_input(request.json, user_id)
    if err:
        return jsonify({"success": False, "message": err[0]}), err[1]

    total_earn = round(price * quantity, 2)
    sim_date = get_user_sim_date_str(user_id)
    currency = get_currency(company)
    
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            # 매수(users -> holdings)와 잠금 순서를 일치시켜 동시 매수·매도 데드락 방지
            cursor.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user_id,))

            # 보유 수량(quantity)이 매도량보다 클 때만 차감하도록 DB단에서 강제함.
            # rowcount가 0이면 수량 부족으로 간주하여 롤백 처리.
            update_stock_sql = "UPDATE holdings SET quantity = quantity - %s WHERE user_id=%s AND company_name=%s AND quantity >= %s"
            cursor.execute(update_stock_sql, (quantity, user_id, company, quantity))

            if cursor.rowcount == 0:
                conn.rollback()
                return jsonify({"success": False, "message": "매도 가능한 수량이 부족합니다."}), 400

            cursor.execute("DELETE FROM holdings WHERE user_id=%s AND company_name=%s AND quantity = 0", (user_id, company))

            balance_col = "money" if currency == "KRW" else "money_usd"
            cursor.execute(f"UPDATE users SET {balance_col} = {balance_col} + %s WHERE id = %s", (total_earn, user_id))
            
            cursor.execute("INSERT INTO trade_logs (user_id, type, company_name, quantity, price, total_price, sim_date, currency) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", (user_id, 'SELL', company, quantity, price, total_earn, sim_date, currency))
        
        conn.commit()
        calculate_and_record_asset(user_id)
        return jsonify({"success": True, "message": "매도 성공"})
    except Exception as e:
        conn.rollback()
        print(e)
        return jsonify({"success": False, "message": str(e)}), 500
    finally:
        conn.close()

@app.route('/trade/portfolio', methods=['GET'])
def get_portfolio():
    user = get_current_user()
    if not user: return jsonify([])
    try:
        prices = {}
        for name in TICKERS.keys():
            p = redis_client.get(f"sim:{user['id']}:price:{name}")
            if p: prices[name] = float(p)
    except: prices = {}
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT company_name, quantity, average_price FROM holdings WHERE user_id=%s", (user['id'],))
            holdings = cursor.fetchall()
            result = []
            for h in holdings:
                c_price = prices.get(h['company_name'], 0)
                avg = float(h['average_price'])
                profit = ((c_price - avg) / avg) * 100 if avg > 0 else 0
                result.append({"company": h['company_name'], "quantity": h['quantity'], "average_price": avg, "current_price": c_price, "profit_rate": round(profit, 2)})
            return jsonify(result)
    finally:
        conn.close()

@app.route('/trade/asset-history', methods=['GET'])
def get_asset_history():
    user = get_current_user()
    if not user: return jsonify([])
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT sim_date, total_asset FROM asset_history WHERE user_id=%s ORDER BY id ASC", (user['id'],))
            rows = cursor.fetchall()
            data = [{"x": r['sim_date'], "y": float(r['total_asset'])} for r in rows]
            return jsonify(data)
    finally:
        conn.close()

@app.route('/trade/chart/<path:company_name>', methods=['GET'])
def get_chart_data(company_name):
    user = get_current_user()
    if not user: return jsonify([])
    key = f"sim:{user['id']}:history:{company_name}"
    raw_data = redis_client.lrange(key, 0, -1)
    return jsonify([json.loads(item) for item in raw_data])

@app.route('/trade/history', methods=['GET'])
def get_history():
    user = get_current_user()
    if not user: return jsonify([])
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            sql = """
                SELECT type, company_name, quantity, price, total_price, created_at, sim_date, currency 
                FROM trade_logs 
                WHERE user_id=%s 
                ORDER BY created_at DESC
            """
            cursor.execute(sql, (user['id'],))
            return jsonify(cursor.fetchall())
    finally:
        conn.close()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, threaded=True)