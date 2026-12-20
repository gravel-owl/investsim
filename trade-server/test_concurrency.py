"""
InvestSim 데이터 정합성 & 동시성(Race Condition) 검증 테스트 스크립트

실행 방법:
1. 수정된 app.py를 trade-server/app.py에 반영하고 컨테이너를 재빌드·실행합니다.
   docker compose up -d --build
2. 아래 명령으로 테스트를 실행합니다 (pip install requests 필요).
   python3 test_concurrency.py --base-url http://localhost
"""
from __future__ import annotations
import argparse
import math
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests


def register_and_login(base_url: str) -> tuple[requests.Session, str]:
    session = requests.Session()
    username = f"test_conc_{uuid.uuid4().hex[:8]}"
    password = "testpassword123!"

    reg = session.post(
        f"{base_url}/auth/register",
        json={"username": username, "password": password},
        timeout=10,
    )
    assert reg.status_code == 200 and reg.json().get("success"), f"회원가입 실패: {reg.text}"

    login = session.post(
        f"{base_url}/auth/login",
        json={"username": username, "password": password},
        timeout=10,
    )
    assert login.status_code == 200 and login.json().get("success"), f"로그인 실패: {login.text}"
    return session, username


def get_balance(session: requests.Session, base_url: str) -> float:
    r = session.get(f"{base_url}/auth/me", timeout=10)
    assert r.status_code == 200, f"/auth/me 실패: {r.text}"
    return float(r.json()["money"])


def get_stock_price(session: requests.Session, base_url: str, company: str) -> float:
    r = session.get(f"{base_url}/trade/list", timeout=10)
    assert r.status_code == 200, f"/trade/list 실패: {r.text}"
    for s in r.json().get("stocks", []):
        if s["name"] == company:
            return float(s["price"])
    raise RuntimeError(f"종목을 찾을 수 없음: {company}")


def get_holding(session: requests.Session, base_url: str, company: str) -> dict | None:
    r = session.get(f"{base_url}/trade/portfolio", timeout=10)
    assert r.status_code == 200, f"/trade/portfolio 실패: {r.text}"
    for h in r.json():
        if h["company"] == company:
            return h
    return None


def test_input_and_price_validation(base_url: str, company: str):
    print("\n[1] 입력값(음수/0 수량) 및 클라이언트 가격 조작 차단 테스트")
    session, _ = register_and_login(base_url)
    initial_balance = get_balance(session, base_url)
    server_price = get_stock_price(session, base_url, company)

    # 1-1. 음수 수량 매수 차단
    r_neg = session.post(
        f"{base_url}/trade/buy",
        json={"company": company, "price": server_price, "quantity": -10},
        timeout=10,
    )
    assert r_neg.status_code == 400, f"음수 매수가 차단되지 않음: {r_neg.status_code} {r_neg.text}"

    # 1-2. 0주 매수 차단
    r_zero = session.post(
        f"{base_url}/trade/buy",
        json={"company": company, "price": server_price, "quantity": 0},
        timeout=10,
    )
    assert r_zero.status_code == 400, f"0주 매수가 차단되지 않음: {r_zero.status_code} {r_zero.text}"

    # 1-3. 음수 수량 매도 차단
    r_neg_sell = session.post(
        f"{base_url}/trade/sell",
        json={"company": company, "price": server_price, "quantity": -5},
        timeout=10,
    )
    assert r_neg_sell.status_code == 400, f"음수 매도가 차단되지 않음: {r_neg_sell.status_code} {r_neg_sell.text}"

    assert math.isclose(get_balance(session, base_url), initial_balance, abs_tol=1e-2), "차단된 요청으로 잔액이 변함"

    # 1-4. 클라이언트 조작 가격(1원) 무시 및 서버 시세 강제 적용 확인
    r_tamper = session.post(
        f"{base_url}/trade/buy",
        json={"company": company, "price": 1, "quantity": 1},
        timeout=10,
    )
    assert r_tamper.status_code == 200, f"정상 매수 실패: {r_tamper.text}"
    after_balance = get_balance(session, base_url)
    expected_balance = initial_balance - server_price
    assert math.isclose(after_balance, expected_balance, abs_tol=1e-2), (
        f"클라이언트 가격 조작 방어 실패! 예상 잔액={expected_balance}, 실제 잔액={after_balance}"
    )
    print(f"  PASS: 음수/0주 차단(400), 조작 가격(1원) 무시 후 서버 시세({server_price:,.0f}원) 정상 차감")


def test_average_price_accuracy(base_url: str, company: str):
    print("\n[2] 분할 매수 평균 단가(average_price) 정합성 테스트")
    session, _ = register_and_login(base_url)

    p1 = get_stock_price(session, base_url, company)
    q1 = 10
    r1 = session.post(f"{base_url}/trade/buy", json={"company": company, "quantity": q1}, timeout=10)
    assert r1.status_code == 200, f"1차 매수 실패: {r1.text}"

    # 주가가 다른 날로 이동할 때까지 최대 10일 전진
    p2 = p1
    for _ in range(10):
        session.post(f"{base_url}/trade/next-day", timeout=10)
        p2 = get_stock_price(session, base_url, company)
        if not math.isclose(p1, p2):
            break

    q2 = 10
    r2 = session.post(f"{base_url}/trade/buy", json={"company": company, "quantity": q2}, timeout=10)
    assert r2.status_code == 200, f"2차 매수 실패: {r2.text}"

    holding = get_holding(session, base_url, company)
    assert holding is not None
    expected_avg = ((p1 * q1) + (p2 * q2)) / (q1 + q2)
    actual_avg = float(holding["average_price"])
    assert holding["quantity"] == q1 + q2
    assert math.isclose(actual_avg, expected_avg, abs_tol=0.05), (
        f"평균 단가 불일치! 예상={expected_avg:.2f}, 실제={actual_avg:.2f}"
    )
    print(f"  PASS: 1차({p1:,.0f}원 x {q1}주) + 2차({p2:,.0f}원 x {q2}주) -> 평균 단가 {actual_avg:,.2f}원 (예상 {expected_avg:,.2f}원)")


def test_concurrent_buy_and_sell(base_url: str, company: str, extra_requests: int = 30, workers: int = 30):
    print(f"\n[3] 동시 매수/매도 Race Condition 테스트 (동시 워커 {workers}개)")
    session, _ = register_and_login(base_url)
    cookie_jar = session.cookies.get_dict()

    initial_balance = get_balance(session, base_url)
    price = get_stock_price(session, base_url, company)

    # 초기 잔액으로 살 수 있는 최대 주수보다 extra_requests만큼 초과 발사
    max_buyable = int(initial_balance // price)
    # 요청 수가 너무 많으면 1회당 수량을 키워 총 요청 수를 50~80건 내외로 맞춤
    qty_per_req = max(1, max_buyable // 20)
    expected_success = int(initial_balance // (price * qty_per_req))
    total_buy_requests = expected_success + extra_requests

    barrier_size = min(workers, total_buy_requests)
    barrier = threading.Barrier(barrier_size)

    def send_buy(idx):
        if idx < barrier_size:
            try:
                barrier.wait(timeout=5)
            except threading.BrokenBarrierError:
                pass
        t0 = time.perf_counter()
        r = requests.post(
            f"{base_url}/trade/buy",
            json={"company": company, "quantity": qty_per_req},
            cookies=cookie_jar,
            timeout=15,
        )
        return r.status_code, (time.perf_counter() - t0) * 1000

    t_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        buy_results = list(pool.map(send_buy, range(total_buy_requests)))
    buy_elapsed = time.perf_counter() - t_start

    buy_200 = sum(1 for code, _ in buy_results if code == 200)
    buy_400 = sum(1 for code, _ in buy_results if code == 400)
    buy_5xx = sum(1 for code, _ in buy_results if code >= 500)
    avg_buy_ms = sum(ms for _, ms in buy_results) / len(buy_results)

    after_buy_balance = get_balance(session, base_url)
    holding = get_holding(session, base_url, company)
    actual_qty = holding["quantity"] if holding else 0
    expected_qty = expected_success * qty_per_req
    expected_rem_balance = initial_balance - (expected_qty * price)

    print(
        f"  [동시 매수] 총 {total_buy_requests}건 -> 성공 {buy_200}건(예상 {expected_success}), "
        f"잔액부족 차단 {buy_400}건(예상 {extra_requests}), 5xx {buy_5xx}건 | "
        f"총 {buy_elapsed:.2f}s (평균 {avg_buy_ms:.1f}ms)"
    )
    print(
        f"  [매수 정합성] 보유수량={actual_qty}주(예상 {expected_qty}), "
        f"잔액={after_buy_balance:,.2f}원(예상 {expected_rem_balance:,.2f}원)"
    )

    assert buy_5xx == 0, f"5xx 서버 에러 발생: {buy_5xx}건"
    assert buy_200 == expected_success and buy_400 == extra_requests
    assert actual_qty == expected_qty
    assert after_buy_balance >= 0 and math.isclose(after_buy_balance, expected_rem_balance, abs_tol=1e-2)

    # 동시 매도 테스트: 보유 수량보다 extra_requests만큼 초과 발사
    total_sell_requests = expected_success + extra_requests
    sell_barrier_size = min(workers, total_sell_requests)
    sell_barrier = threading.Barrier(sell_barrier_size)

    def send_sell(idx):
        if idx < sell_barrier_size:
            try:
                sell_barrier.wait(timeout=5)
            except threading.BrokenBarrierError:
                pass
        t0 = time.perf_counter()
        r = requests.post(
            f"{base_url}/trade/sell",
            json={"company": company, "quantity": qty_per_req},
            cookies=cookie_jar,
            timeout=15,
        )
        return r.status_code, (time.perf_counter() - t0) * 1000

    t_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        sell_results = list(pool.map(send_sell, range(total_sell_requests)))
    sell_elapsed = time.perf_counter() - t_start

    sell_200 = sum(1 for code, _ in sell_results if code == 200)
    sell_400 = sum(1 for code, _ in sell_results if code == 400)
    sell_5xx = sum(1 for code, _ in sell_results if code >= 500)
    avg_sell_ms = sum(ms for _, ms in sell_results) / len(sell_results)

    final_balance = get_balance(session, base_url)
    final_holding = get_holding(session, base_url, company)
    final_qty = final_holding["quantity"] if final_holding else 0

    print(
        f"  [동시 매도] 총 {total_sell_requests}건 -> 성공 {sell_200}건(예상 {expected_success}), "
        f"수량부족 차단 {sell_400}건(예상 {extra_requests}), 5xx {sell_5xx}건 | "
        f"총 {sell_elapsed:.2f}s (평균 {avg_sell_ms:.1f}ms)"
    )
    print(
        f"  [매도 정합성] 최종 보유수량={final_qty}주(예상 0), "
        f"최종 잔액={final_balance:,.2f}원(초기 {initial_balance:,.2f}원)"
    )

    assert sell_5xx == 0, f"5xx 서버 에러 발생: {sell_5xx}건"
    assert sell_200 == expected_success and sell_400 == extra_requests
    assert final_qty == 0
    assert math.isclose(final_balance, initial_balance, abs_tol=1e-2)
    print("  PASS: 동시 매수/매도 Race Condition 0건, 최종 잔액·수량 오차 0원!")


def test_mixed_buy_sell_deadlock(base_url: str, company: str, total_requests: int = 120, workers: int = 30):
    print(f"\n[4] 동일 사용자 매수·매도 동시 혼합 데드락 테스트 (총 {total_requests}건, 워커 {workers}개)")
    session, _ = register_and_login(base_url)
    cookie_jar = session.cookies.get_dict()

    # 매도 가능 수량 확보를 위해 사전 20주 매수
    r_init = session.post(f"{base_url}/trade/buy", json={"company": company, "quantity": 20}, timeout=10)
    assert r_init.status_code == 200, f"초기 매수 실패: {r_init.text}"

    barrier_size = min(workers, total_requests)
    barrier = threading.Barrier(barrier_size)

    def send_mixed(idx):
        if idx < barrier_size:
            try:
                barrier.wait(timeout=5)
            except threading.BrokenBarrierError:
                pass
        endpoint = "/trade/buy" if idx % 2 == 0 else "/trade/sell"
        r = requests.post(
            f"{base_url}{endpoint}",
            json={"company": company, "quantity": 1},
            cookies=cookie_jar,
            timeout=15,
        )
        return r.status_code, r.text

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(send_mixed, range(total_requests)))

    err_500 = [txt for code, txt in results if code >= 500]
    deadlocks = [txt for txt in err_500 if "Deadlock" in txt or "1213" in txt]
    ok_200 = sum(1 for code, _ in results if code == 200)
    rej_400 = sum(1 for code, _ in results if code == 400)
    print(
        f"  [매수·매도 혼합] 총 {total_requests}건 -> 성공 {ok_200}건, 차단 {rej_400}건, "
        f"5xx {len(err_500)}건 (데드락 {len(deadlocks)}건)"
    )
    assert len(err_500) == 0, f"혼합 매수·매도 중 5xx 발생 ({len(err_500)}건, 데드락 {len(deadlocks)}건): {err_500[:2]}"
    print("  PASS: 매수·매도 동시 혼합 데드락 0건!")


def test_new_users_first_buy_deadlock(base_url: str, company: str, num_users: int = 30):
    print(f"\n[5] 신규 사용자 {num_users}명 동시 첫 매수 데드락 테스트")
    cookies_list = []
    for _ in range(num_users):
        s, _ = register_and_login(base_url)
        cookies_list.append(s.cookies.get_dict())

    barrier = threading.Barrier(num_users)

    def first_buy(cookie_jar):
        try:
            barrier.wait(timeout=10)
        except threading.BrokenBarrierError:
            pass
        r = requests.post(
            f"{base_url}/trade/buy",
            json={"company": company, "quantity": 1},
            cookies=cookie_jar,
            timeout=15,
        )
        return r.status_code, r.text

    with ThreadPoolExecutor(max_workers=num_users) as pool:
        results = list(pool.map(first_buy, cookies_list))

    err_500 = [txt for code, txt in results if code >= 500]
    deadlocks = [txt for txt in err_500 if "Deadlock" in txt or "1213" in txt]
    ok_200 = sum(1 for code, _ in results if code == 200)
    print(
        f"  [신규 동시 첫 매수] 총 {num_users}명 -> 성공 {ok_200}건, "
        f"5xx {len(err_500)}건 (데드락 {len(deadlocks)}건)"
    )
    assert len(err_500) == 0, f"신규 첫 매수 중 5xx 발생 ({len(err_500)}건, 데드락 {len(deadlocks)}건): {err_500[:2]}"
    print("  PASS: 신규 사용자 동시 첫 매수 데드락 0건!")


def main():
    parser = argparse.ArgumentParser(description="InvestSim 정합성 및 동시성 검증 테스트")
    parser.add_argument("--base-url", default="http://localhost", help="InvestSim 서버 주소")
    parser.add_argument("--company", default="Samsung Electronics", help="테스트 종목명")
    parser.add_argument("--extra", type=int, default=30, help="최대 가능 횟수 대비 초과 발사 요청 수")
    parser.add_argument("--workers", type=int, default=30, help="동시 스레드 수")
    args = parser.parse_args()

    print(f"=== InvestSim 정합성 & 동시성 테스트 시작 ({args.base_url}) ===")
    test_input_and_price_validation(args.base_url, args.company)
    test_average_price_accuracy(args.base_url, args.company)
    test_concurrent_buy_and_sell(args.base_url, args.company, args.extra, args.workers)
    test_mixed_buy_sell_deadlock(args.base_url, args.company, total_requests=120, workers=args.workers)
    test_new_users_first_buy_deadlock(args.base_url, args.company, num_users=30)
    print("\n=== 모든 테스트 통과 ===")


if __name__ == "__main__":
    main()